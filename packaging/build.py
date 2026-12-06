"""Build trigami.exe (portable) and the Windows installer. ARCHITECTURE 1.10, 1.14, M8; docs/PACKAGING.md.

    .venv\\Scripts\\python.exe packaging\\build.py [--backend nuitka|pyinstaller] [--no-installer] [--clean]

Stages: (1) compile one exe with Nuitka onefile (PyInstaller onefile if Nuitka fails or is asked for),
(2) sign it when a certificate is configured, (3) compile the Inno Setup installer when ISCC is found
(it signs the installer and uninstaller itself when a certificate is configured), (4) audit the signature of
every shipped program file (packaging/signature_audit.py; the build fails on an unsigned file that is not in the
reviewed allowlist), (5) write dist/BUILD-INFO.json (sizes, hashes, versions) and dist/SIGNATURE-AUDIT.txt.
Before the installer, the bundled tools (MinGit, ripgrep) are downloaded, SHA-256 checked against their pins and
extracted by packaging/bundled_tools.py. Output goes to dist/.

Runtime data files are never listed one by one: `--include-package-data=trigami` takes every non-code
file under the package (static UI, help pages, catalogs, calibration, builtin extensions, Eyes, the logo),
so a file another feature adds is picked up. `tests/test_packaging.py` checks the shipped files exist.

Signing is wired but optional: set TRIGAMI_SIGN_PFX (path to a .pfx) and TRIGAMI_SIGN_PASSWORD, or
TRIGAMI_SIGN_THUMBPRINT (a certificate in the user's store); TRIGAMI_SIGN_TIMESTAMP overrides the
timestamp server. A third method is Azure Trusted Signing (now called Artifact Signing): set
TRIGAMI_SIGN_ENDPOINT, TRIGAMI_SIGN_ACCOUNT and TRIGAMI_SIGN_PROFILE; the build fetches the signtool dlib
(NuGet package) into packaging/tools/TrustedSigning and uses whatever Azure identity is available (`az login`).
With none set the stage logs "skipped" and the exe is unsigned.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import atexit
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # bundled_tools and signature_audit sit beside this file
import bundled_tools  # noqa: E402
import signature_audit  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "trigami"
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
BUILD_DIR = ROOT / "build"
DIST_DIR = ROOT / "dist"
ENTRY = ROOT / "packaging" / "entry.py"
ISS = ROOT / "packaging" / "trigami.iss"
ICON = PKG / "ui" / "static" / "trigami.ico"
EXE_NAME = "trigami.exe"
ADMIN_HELPER_SRC = ROOT / "private" / "adminhelper"  # open core: the service is Trigami Pro (never in the public export)
ADMIN_HELPER_NAME = "TrigamiAdminHelper.exe"
ADMIN_HELPER_LABEL = "admin-helper/" + ADMIN_HELPER_NAME  # its label in the signature audit (the path below the app folder)
COMPANY = "Trigami"
TIMESTAMP_URL = "http://timestamp.digicert.com"
AZURE_TIMESTAMP_URL = "http://timestamp.acs.microsoft.com"
TOOLS_DIR = ROOT / "packaging" / "tools" / "TrustedSigning"
# The client package was renamed from Microsoft.Trusted.Signing.Client; try the current name first.
DLIB_PACKAGES = ("Microsoft.ArtifactSigning.Client", "Microsoft.Trusted.Signing.Client")

# Packages whose files or lazy imports Nuitka cannot see from the import graph. Whole packages are
# included for the optional parts (TUI, GUI window, sharing, ChatGPT sign-in) so the one exe has them all.
EXTRA_PACKAGES = ("trigami", "textual", "rich", "clr_loader", "pythonnet", "httpx", "httpcore", "anyio",
                  "h11", "certifi", "cryptography", "spake2", "zeroconf", "ifaddr", "markdown_it", "mdit_py_plugins",
                  "linkify_it", "pygments", "pypdfium2", "pypdfium2_raw",
                  "xlsxwriter", "docx", "pptx", "lxml", "PIL")  # build 72: pypdfium2 draws PDF pages (view_document); pdfium.dll rides in pypdfium2_raw
# Packages whose data files (not just code) are needed at run time, besides all of `trigami`.
DATA_PACKAGES = ("trigami", "textual", "rich", "clr_loader", "pythonnet", "certifi", "docx", "pptx")  # 1.22.0: python-docx and python-pptx load their template files at run time


# Open core (2.0): the Pro features live in the private package `trigami_pro` (private/trigami_pro, never in the public repo or
# wheel). The signed installer compiles it in; a release build without it is refused (an explicit `--free` build may skip it).
PRIVATE = ROOT / "private"
PRO_PACKAGE = "trigami_pro"


def pro_source(private: Path | None = None) -> Path | None:
    """The private Pro package folder when this checkout has it, else None (the public export has no private/)."""
    pkg = (PRIVATE if private is None else private) / PRO_PACKAGE
    return pkg if (pkg / "__init__.py").is_file() else None


BUILDFLAGS = PKG / "licensing" / "buildflags.py"
CONFIG_FILE = ROOT / "packaging" / "config.json"
_FLAG_RE = re.compile(r"^ALLOW_TEST_KEYS\s*=\s*(True|False)\s*$", re.M)


# ---- pure helpers (unit tested) -----------------------------------------------------------------

def read_test_key_flag(path: Path | None = None) -> bool:
    path = BUILDFLAGS if path is None else path  # resolved at call time, so a test can point the module at a temp copy
    m = _FLAG_RE.search(path.read_text(encoding="utf-8"))
    if not m:
        raise RuntimeError("no ALLOW_TEST_KEYS line in %s" % path)
    return m.group(1) == "True"


def write_test_key_flag(value: bool, path: Path | None = None) -> None:
    path = BUILDFLAGS if path is None else path
    text = path.read_text(encoding="utf-8")
    if not _FLAG_RE.search(text):
        raise RuntimeError("no ALLOW_TEST_KEYS line in %s" % path)
    path.write_text(_FLAG_RE.sub("ALLOW_TEST_KEYS = %s" % value, text, count=1), encoding="utf-8")


def licensing_required(config: Path = CONFIG_FILE, env: dict | None = None) -> bool:
    """The owner switches this on (packaging/config.json, or TRIGAMI_LICENSING_REQUIRED=1) once the production public
    key is pasted in; from then on a build with an empty or unreadable key table is refused."""
    env = os.environ if env is None else env
    if str(env.get("TRIGAMI_LICENSING_REQUIRED", "")).strip().lower() in ("1", "true", "yes"):
        return True
    try:
        return bool(json.loads(config.read_text(encoding="utf-8")).get("LICENSING_REQUIRED"))
    except (OSError, ValueError, AttributeError):
        return False


_LICENSE_PROBE = r"""
import json, sys, tempfile
sys.path.insert(0, sys.argv[1])
from trigami.licensing import keys, manager
from trigami.licensing.token import public_key
bad = []
for kid, raw in keys.LICENSE_PUBLIC_KEYS.items():
    try:
        public_key(raw)
    except Exception:
        bad.append(kid)
with tempfile.TemporaryDirectory() as d:
    configured = manager.LicenseManager(d).configured
print(json.dumps({"keys": len(keys.LICENSE_PUBLIC_KEYS), "bad": bad, "configured": configured}))
"""


def licensing_problems(root: Path = ROOT, *, qa: bool, required: bool, runner=None) -> list[str]:
    """What stops this build from shipping: a release build must have the test-key flag off; when licensing is
    required, the license key table must be non-empty, every key must parse and LicenseManager must be configured."""
    problems = []
    flag = root / "trigami" / "licensing" / "buildflags.py"
    if not qa and read_test_key_flag(flag):
        problems.append("trigami/licensing/buildflags.py has ALLOW_TEST_KEYS = True; a release build must have it False")
    if required:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("TRIGAMI_")}
        try:
            if runner is not None:
                out = runner(root)
            else:
                p = subprocess.run([sys.executable, "-I", "-c", _LICENSE_PROBE, str(root)], capture_output=True,
                                   text=True, timeout=60, env=env)
                out = json.loads(p.stdout.strip().splitlines()[-1])
        except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
            return problems + ["could not check the license keys (%s)" % type(exc).__name__]
        if not out.get("keys"):
            problems.append("LICENSING_REQUIRED is on but LICENSE_PUBLIC_KEYS is empty (paste the production public key)")
        if out.get("bad"):
            problems.append("LICENSE_PUBLIC_KEYS entries that do not parse: %s" % ", ".join(out["bad"]))
        if not out.get("configured"):
            problems.append("LICENSING_REQUIRED is on but LicenseManager(...).configured is False")
    return problems


def read_version(root: Path = ROOT) -> str:
    text = (root / "trigami" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    if not m:
        raise RuntimeError("no __version__ in trigami/__init__.py")
    return m.group(1)


def read_build(root: Path = ROOT) -> str:
    text = (root / "trigami" / "brand.py").read_text(encoding="utf-8")
    m = re.search(r'^BUILD\s*=\s*["\']([^"\']+)["\']', text, re.M)
    if not m:
        raise RuntimeError("no BUILD in trigami/brand.py")
    return m.group(1)


def read_release_date(root: Path = ROOT) -> str:
    text = (root / "trigami" / "brand.py").read_text(encoding="utf-8")
    m = re.search(r"^RELEASE_DATE\s*=\s*[\"']([^\"']+)[\"']", text, re.M)
    if not m:
        raise RuntimeError("no RELEASE_DATE in trigami/brand.py")
    return m.group(1)


def windows_version(version: str, build: str) -> str:
    """A four-part number for the exe's version resource: 0.1.0 + build 7 -> 0.1.0.7 (non-numeric parts become 0)."""
    parts = [int(p) if p.isdigit() else 0 for p in re.split(r"[.\-+]", version)[:3]]
    parts += [0] * (3 - len(parts))
    parts.append(int(build) if build.isdigit() else 0)
    return ".".join(str(p) for p in parts)


def source_hash(pkg: Path = PKG, extra: Path | None = None) -> str:
    """A short hash of every file under the package (and the Pro package, when given), so a cached unpack folder is never
    reused by a different build."""
    h = hashlib.sha256()
    for root, tag in ((pkg, ""), (extra, "pro:")):
        if root is None:
            continue
        for f in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
            h.update((tag + f.relative_to(root).as_posix()).encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


def runtime_data_files(pkg: Path = PKG) -> list[str]:
    """Every non-code file the package ships (relative POSIX paths); what --include-package-data picks up."""
    return sorted(p.relative_to(pkg).as_posix() for p in pkg.rglob("*")
                  if p.is_file() and p.suffix not in (".py", ".pyc", ".pyo") and "__pycache__" not in p.parts)


def onefile_cache_spec(version: str, srchash: str) -> str:
    """Where the onefile exe unpacks (and reuses) its files: per user, per version and source hash."""
    return "{CACHE_DIR}/Trigami/%s-%s" % (version, srchash)


def nuitka_command(python: str, version: str, build: str, out_dir: Path, srchash: str, *, entry: Path = ENTRY,
                   icon: Path = ICON, jobs: int | None = None, pro: bool = False) -> list[str]:
    wv = windows_version(version, build)
    cmd = [python, "-m", "nuitka",
           "--mode=onefile",
           "--assume-yes-for-downloads",
           "--output-dir=%s" % out_dir, "--output-filename=%s" % EXE_NAME,
           "--windows-console-mode=force",  # a real console program: shells wait for it, pipes work, the terminal view has a
           # console. The Start menu runs the window app through conhost --headless so no console shows (trigami.iss)
           "--windows-icon-from-ico=%s" % icon,
           "--company-name=%s" % COMPANY, "--product-name=Trigami",
           "--file-description=Trigami, the safe-by-default local AI agent harness",
           "--file-version=%s" % wv, "--product-version=%s" % wv,
           "--copyright=MIT License",
           "--onefile-tempdir-spec=%s" % onefile_cache_spec(version, srchash)]
    cmd += ["--include-package=%s" % p for p in EXTRA_PACKAGES]
    if pro:  # open core: compiled in like the rest (the folder is on PYTHONPATH through build_env); no source files ship
        cmd.append("--include-package=%s" % PRO_PACKAGE)
    cmd += ["--include-package-data=%s" % p for p in DATA_PACKAGES]
    cmd.append("--enable-plugin=tk-inter")  # build 46: the Clip shortcut's region overlay and question box use tkinter
    cmd.append("--include-data-files=%s=THIRD_PARTY_NOTICES.md" % NOTICES)  # the portable exe carries its notices too
    if jobs:
        cmd.append("--jobs=%d" % jobs)
    cmd.append(str(entry))
    return cmd


def pyinstaller_command(python: str, out_dir: Path, work_dir: Path, *, entry: Path = ENTRY,
                        icon: Path = ICON, pro: bool = False) -> list[str]:
    cmd = [python, "-m", "PyInstaller", "--noconfirm", "--onefile", "--name", "trigami",
           "--distpath", str(out_dir), "--workpath", str(work_dir), "--specpath", str(work_dir),
           "--icon", str(icon), "--paths", str(ROOT)]
    if pro:
        cmd += ["--paths", str(PRIVATE)]
    for p in EXTRA_PACKAGES + ((PRO_PACKAGE,) if pro else ()):
        cmd += ["--collect-all", p]
    cmd.append(str(entry))
    return cmd


def signing_config(env: dict | None = None) -> dict | None:
    """The certificate settings from the environment, or None when signing is not configured (the stage is skipped)."""
    env = os.environ if env is None else env
    stamp = env.get("TRIGAMI_SIGN_TIMESTAMP") or TIMESTAMP_URL
    if env.get("TRIGAMI_SIGN_PFX"):
        return {"kind": "pfx", "pfx": env["TRIGAMI_SIGN_PFX"], "password": env.get("TRIGAMI_SIGN_PASSWORD", ""),
                "timestamp": stamp}
    if env.get("TRIGAMI_SIGN_THUMBPRINT"):
        return {"kind": "store", "thumbprint": env["TRIGAMI_SIGN_THUMBPRINT"], "timestamp": stamp}
    if env.get("TRIGAMI_SIGN_ENDPOINT") and env.get("TRIGAMI_SIGN_ACCOUNT") and env.get("TRIGAMI_SIGN_PROFILE"):
        return {"kind": "azure", "endpoint": env["TRIGAMI_SIGN_ENDPOINT"], "account": env["TRIGAMI_SIGN_ACCOUNT"],
                "profile": env["TRIGAMI_SIGN_PROFILE"],
                "timestamp": env.get("TRIGAMI_SIGN_TIMESTAMP") or AZURE_TIMESTAMP_URL,
                "dlib": None, "metadata": None}  # dlib and metadata are filled in by prepare_azure()
    return None


def azure_metadata(cfg: dict) -> dict:
    """The metadata.json content the Trusted Signing dlib reads (key names from Microsoft's signtool setup docs)."""
    return {"Endpoint": cfg["endpoint"], "CodeSigningAccountName": cfg["account"],
            "CertificateProfileName": cfg["profile"]}


def write_azure_metadata(cfg: dict, directory: Path | None = None) -> Path:
    d = Path(directory) if directory else Path(tempfile.mkdtemp(prefix="trigami-sign-"))
    path = d / "metadata.json"
    path.write_text(json.dumps(azure_metadata(cfg), indent=2), encoding="utf-8")
    return path


def find_dlib(tools_dir: Path = TOOLS_DIR) -> Path | None:
    """Azure.CodeSigning.Dlib.dll (x64) under the tools folder, whatever the package folder is called."""
    if not tools_dir.is_dir():
        return None
    for cand in sorted(tools_dir.rglob("Azure.CodeSigning.Dlib.dll")):
        if cand.parent.name.lower() == "x64" and cand.parent.parent.name.lower() == "bin":
            return cand
    return None


def _download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "trigami-build"})
    with urllib.request.urlopen(req, timeout=120) as r, dest.open("wb") as f:
        shutil.copyfileobj(r, f)


def fetch_dlib(tools_dir: Path = TOOLS_DIR) -> Path | None:
    """Download the signtool dlib NuGet package into tools_dir (nuget.exe if present, else the .nupkg over HTTPS)."""
    found = find_dlib(tools_dir)
    if found:
        return found
    tools_dir.mkdir(parents=True, exist_ok=True)
    nuget = shutil.which("nuget")
    for pkg in DLIB_PACKAGES:
        try:
            if nuget:
                subprocess.call([nuget, "install", pkg, "-OutputDirectory", str(tools_dir), "-ExcludeVersion",
                                 "-NonInteractive"])
            else:
                nupkg = tools_dir / (pkg + ".nupkg")
                try:
                    _download("https://www.nuget.org/api/v2/package/" + pkg, nupkg)
                except Exception:
                    index = urllib.request.urlopen(
                        "https://api.nuget.org/v3-flatcontainer/%s/index.json" % pkg.lower(), timeout=60).read()
                    ver = json.loads(index)["versions"][-1]
                    _download("https://www.nuget.org/api/v2/package/%s/%s" % (pkg, ver), nupkg)
                with zipfile.ZipFile(nupkg) as z:
                    z.extractall(tools_dir / pkg)
                nupkg.unlink()
            if find_dlib(tools_dir):
                break
        except Exception as e:
            log("could not fetch %s: %s" % (pkg, e))
    return find_dlib(tools_dir)


def prepare_azure(cfg: dict) -> dict | None:
    """Fill in the dlib path and a temp metadata.json; None (logged) when the dlib cannot be found or downloaded."""
    if cfg["kind"] != "azure":
        return cfg
    dlib = fetch_dlib()
    if not dlib:
        log("Azure Trusted Signing: Azure.CodeSigning.Dlib.dll not found and the download failed")
        return None
    meta = write_azure_metadata(cfg)
    atexit.register(shutil.rmtree, str(meta.parent), True)
    return dict(cfg, dlib=str(dlib), metadata=str(meta))


def signtool_args(cfg: dict) -> list[str]:
    if cfg["kind"] == "azure":
        return ["sign", "/v", "/debug", "/fd", "SHA256", "/tr", cfg["timestamp"], "/td", "SHA256",
                "/dlib", cfg["dlib"], "/dmdf", cfg["metadata"]]
    args =["sign", "/fd", "SHA256", "/tr", cfg["timestamp"], "/td", "SHA256"]
    if cfg["kind"] == "pfx":
        args += ["/f", cfg["pfx"]] + (["/p", cfg["password"]] if cfg["password"] else [])
    else:
        args += ["/sha1", cfg["thumbprint"]]
    return args


def signtool_command(signtool: str, cfg: dict, target: Path) -> list[str]:
    return [signtool] + signtool_args(cfg) + [str(target)]


def inno_sign_template(signtool: str, cfg: dict) -> str:
    """The command line Inno Setup runs to sign the installer and uninstaller ($f is the file; $q is a quote)."""
    return subprocess.list2cmdline([signtool] + signtool_args(cfg)).replace('"', "$q") + " $f"


def iscc_command(iscc: str, version: str, build: str, exe: Path, out_dir: Path, *, sign_template: str | None = None,
                 iss: Path = ISS, tools_dir: Path = bundled_tools.BUNDLED_DIR, helper: Path | None = None) -> list[str]:
    cmd = [iscc, "/Qp", "/DAppVersion=%s" % version, "/DAppBuild=%s" % build,
           "/DWinVersion=%s" % windows_version(version, build), "/DSourceExe=%s" % exe,
           "/DSourceDir=%s" % ROOT, "/DToolsDir=%s" % tools_dir, "/O%s" % out_dir]
    if helper is not None:
        cmd.append("/DAdminHelperExe=%s" % helper)
    if sign_template:
        cmd += ["/DSigned=1", "/Strigami=%s" % sign_template]
    cmd.append(str(iss))
    return cmd


def find_tool(names: list[str], extra_dirs: list[str]) -> str | None:
    for n in names:
        found = shutil.which(n)
        if found:
            return found
    for d in extra_dirs:
        for n in names:
            p = Path(d) / n
            if p.is_file():
                return str(p)
    return None


def find_iscc(explicit: str | None = None, env: dict | None = None) -> str | None:
    env = os.environ if env is None else env
    explicit = explicit or env.get("ISCC")
    if explicit:
        return explicit if Path(explicit).is_file() else None
    dirs = []
    for var in ("LOCALAPPDATA", "ProgramFiles(x86)", "ProgramFiles"):
        base = env.get(var)
        if base:
            dirs += [str(Path(base) / "Programs" / "Inno Setup 6"), str(Path(base) / "Inno Setup 6")]
    return find_tool(["ISCC.exe"], dirs)


def find_signtool(env: dict | None = None) -> str | None:
    env = os.environ if env is None else env
    found = find_tool(["signtool.exe"], [])
    if found:
        return found
    base = Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    if base.is_dir():
        for cand in sorted(base.glob("*/x64/signtool.exe"), reverse=True):
            return str(cand)
    return None


def file_info(path: Path) -> dict:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    size = path.stat().st_size
    return {"file": path.name, "bytes": size, "mb": round(size / 1048576, 1), "sha256": h.hexdigest()}


# Build 83: the update manifest (dist/latest.json) that the app's update check reads from trigami.dev.
MIN_UPDATE_VERSION = "1.19.0"  # the first version with the updater; older versions never check
DOWNLOAD_BASE = "https://trigami.dev/download/"
NOTES_DIR = ROOT / "docs" / "release" / "notes"


def write_latest_json(installer: Path, version: str, build: str, date: str, notes_dir: Path, out: Path) -> dict:
    """Build 83: write the update manifest for a finished, signed installer and check it with the app's own parser.

    Raises ValueError when the version is not three plain numbers or the manifest does not parse; ImportError when
    trigami.update is missing (the build must fail then, not skip the check)."""
    if not re.fullmatch(r"\d{1,4}\.\d{1,4}\.\d{1,4}", version):
        raise ValueError("version %r is not a plain x.y.z number" % version)
    info = file_info(installer)
    notes_file = Path(notes_dir) / (version + ".txt")
    if notes_file.is_file():
        notes = notes_file.read_text(encoding="utf-8").replace("\r\n", "\n")
    else:
        log("WARNING: no release notes file %s; the update notice will have no notes" % notes_file)
        notes = ""
    data = {"version": version, "build": str(build), "url": DOWNLOAD_BASE + "Trigami-Setup-%s.exe" % version,
            "sha256": info["sha256"], "size": info["bytes"], "notes": notes,
            "min_version": MIN_UPDATE_VERSION, "date": date}
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    from trigami import update  # lazily; a missing module fails the build
    update.parse_manifest(text.encode("utf-8"), test_mode=False, manifest_url=update.PRODUCTION_URL)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return data


# ---- stages ---------------------------------------------------------------------------------------

def log(msg: str) -> None:
    print("[build] " + msg, flush=True)


def run(cmd: list[str], **kw) -> int:
    log("run: " + " ".join(('"%s"' % c if " " in c else c) for c in cmd))
    return subprocess.call(cmd, **kw)


def build_env() -> dict:
    env = dict(os.environ)
    # compile THIS checkout, not an editable install somewhere else
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    if pro_source() is not None:  # open core: the private Pro package is compiled from this checkout too
        env["PYTHONPATH"] = str(PRIVATE) + os.pathsep + env["PYTHONPATH"]
    # Nuitka's cache (downloaded compilers, ccache objects, bytecode) outlives a checkout: TRIGAMI_BUILD_CACHE (for example E:/Trigami/build-cache)
    # keeps a warm rebuild short. Without it the cache stays inside the repo, as before.
    shared = env.get("TRIGAMI_BUILD_CACHE")
    if shared:
        Path(shared).mkdir(parents=True, exist_ok=True)
        env["NUITKA_CACHE_DIR"] = shared
    env.setdefault("NUITKA_CACHE_DIR", str(BUILD_DIR / "nuitka-cache"))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def find_csc(env: dict | None = None) -> str | None:
    """The in-box C# 5 compiler of .NET Framework 4.x (every Windows 10 and 11 has it)."""
    env = os.environ if env is None else env
    p = Path(env.get("SystemRoot") or r"C:\Windows") / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    return str(p) if p.is_file() else None


def csc_command(csc: str, out: Path, src: Path = ADMIN_HELPER_SRC) -> list[str]:
    """Compile the admin helper service (build 38a, item 4d): the allowlist is embedded so it sits under the signature."""
    return [csc, "/nologo", "/target:exe", "/platform:x64", "/optimize+", "/warnaserror+", "/out:%s" % out,
            "/resource:%s,allowlist.txt" % (src / "allowlist.txt"), "/r:System.ServiceProcess.dll", str(src / "TrigamiAdminHelper.cs")]


def build_admin_helper() -> Path | None:
    """Compile private/adminhelper into dist/admin-helper/TrigamiAdminHelper.exe and run its --self-test. The caller signs it."""
    csc = find_csc()
    if not csc:
        log("admin helper: csc.exe (.NET Framework 4.x) not found")
        return None
    out = DIST_DIR / "admin-helper" / ADMIN_HELPER_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    if run(csc_command(csc, out)) != 0 or not out.is_file():
        log("admin helper: compile failed")
        return None
    if run([str(out), "--self-test"]) != 0:
        log("admin helper: self-test failed")
        return None
    return out


def build_exe(backend: str, jobs: int | None, pro: bool = True) -> Path | None:
    version, build = read_version(), read_build()
    out = BUILD_DIR / backend
    DIST_DIR.mkdir(exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    pro_dir = pro_source() if pro else None
    if backend == "nuitka":
        cmd = nuitka_command(sys.executable, version, build, out, source_hash(extra=pro_dir), jobs=jobs, pro=pro_dir is not None)
    else:
        cmd = pyinstaller_command(sys.executable, out, BUILD_DIR / "pyinstaller-work", pro=pro_dir is not None)
    started = time.time()
    rc = run(cmd, cwd=str(ROOT), env=build_env())
    exe = out / EXE_NAME
    if rc != 0 or not exe.is_file():
        log("%s build failed (exit %s)" % (backend, rc))
        return None
    log("%s build took %.0f s" % (backend, time.time() - started))
    final = DIST_DIR / EXE_NAME
    shutil.copy2(exe, final)
    return final


def sign(target: Path) -> str:
    cfg = signing_config()
    if cfg is None:
        log("signing skipped: no certificate configured (set TRIGAMI_SIGN_PFX, TRIGAMI_SIGN_THUMBPRINT or the "
            "TRIGAMI_SIGN_ENDPOINT/ACCOUNT/PROFILE trio); %s is unsigned" % target.name)
        return "skipped"
    cfg = prepare_azure(cfg)
    if cfg is None:
        raise SystemExit("signing %s failed: no Trusted Signing dlib" % target.name)
    tool = find_signtool()
    if not tool:
        log("signing skipped: signtool.exe not found (install the Windows SDK); %s is unsigned" % target.name)
        return "skipped"
    if run(signtool_command(tool, cfg, target)) != 0:
        raise SystemExit("signing %s failed" % target.name)
    log("signed " + target.name)
    return "signed"


def build_installer(exe: Path, iscc_arg: str | None, helper: Path | None = None) -> tuple[Path | None, str]:
    iscc = find_iscc(iscc_arg)
    if not iscc:
        log("installer skipped: Inno Setup (ISCC.exe) not found; pass --iscc PATH or set ISCC")
        return None, "skipped"
    version, build = read_version(), read_build()
    cfg, tool = signing_config(), find_signtool()
    if cfg:
        cfg = prepare_azure(cfg)
    template = inno_sign_template(tool, cfg) if cfg and tool else None
    if not template:
        log("installer signing skipped: no certificate or no signtool; the installer will be unsigned")
    if run(iscc_command(iscc, version, build, exe, DIST_DIR, sign_template=template, helper=helper), cwd=str(ROOT)) != 0:
        log("installer build failed")
        return None, "failed"
    out = DIST_DIR / ("Trigami-Setup-%s.exe" % version)
    return (out if out.is_file() else None), ("signed" if template else "skipped")


def shipped_files(exe: Path, setup: Path | None, tools_root: Path | None, pins=bundled_tools.PINS,
                  helper: Path | None = None) -> tuple[list, set]:
    """Every program file the release ships, as [(label, path)], and the labels that are ours. The labels of the bundled
    tools are their install paths below the app folder (`tools/mingit/cmd/git.exe`). The uninstaller lives inside the
    installer (signed by Inno Setup) and is not a separate file."""
    files = [(exe.name, exe)]
    ours = {exe.name}
    if helper is not None:  # the admin helper service: ours, signed like trigami.exe (the audit holds it to the same signer)
        files.append((ADMIN_HELPER_LABEL, helper))
        ours.add(ADMIN_HELPER_LABEL)
    if setup is not None:
        files.append((setup.name, setup))
        ours.add(setup.name)
    if tools_root is not None:
        for pin in pins:
            files += signature_audit.collect(Path(tools_root) / pin["name"], "tools/" + pin["name"])
    return files, ours


def audit_stage(exe: Path, setup: Path | None, tools_root: Path | None, *, runner=signature_audit.default_runner,
                env: dict | None = None, helper: Path | None = None):
    """Run the signature audit and write dist/SIGNATURE-AUDIT.txt. Returns the Result (or None if it could not run)."""
    env = os.environ if env is None else env
    files, ours = shipped_files(exe, setup, tools_root, helper=helper)
    expect = env.get("TRIGAMI_SIGN_EXPECT_SUBJECT", "")  # a CN, or a whole subject line with CN=...
    if "CN=" in expect:
        expect = signature_audit.common_name(expect)
    try:
        res = signature_audit.run_audit(files, ours, expected_signer=expect,
                                        allow_unsigned_ours=signing_config(env) is None, runner=runner)
    except Exception as e:  # PowerShell missing, bad JSON, a broken allowlist: the audit did not pass
        log("signature audit could not run: %s" % e)
        return None
    report = signature_audit.format_report(res)
    DIST_DIR.mkdir(exist_ok=True)
    (DIST_DIR / "SIGNATURE-AUDIT.txt").write_text(report, encoding="utf-8")
    print(report, flush=True)
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build trigami.exe and the Windows installer.")
    ap.add_argument("--backend", choices=["nuitka", "pyinstaller"], default="nuitka")
    ap.add_argument("--no-fallback", action="store_true", help="do not try PyInstaller when Nuitka fails")
    ap.add_argument("--no-installer", action="store_true")
    ap.add_argument("--iscc", help="path to ISCC.exe (Inno Setup compiler)")
    ap.add_argument("--jobs", type=int, help="parallel C compile jobs for Nuitka")
    ap.add_argument("--clean", action="store_true", help="delete build/ and dist/ first")
    ap.add_argument("--skip-exe", action="store_true", help="reuse dist/trigami.exe (installer only)")
    ap.add_argument("--free", action="store_true",
                    help="build without the private Pro package (private/trigami_pro): a Free-only exe. Without this flag a "
                         "checkout that lacks private/trigami_pro is refused, so a release never ships without Pro by accident.")
    ap.add_argument("--qa-test-keys", action="store_true",
                    help="QA build: lets the app honor the TRIGAMI_LICENSE_TEST_PUBKEY family of variables "
                         "(sets buildflags.ALLOW_TEST_KEYS for this build only). Never use for a release.")
    args = ap.parse_args(argv)
    if sys.platform != "win32":
        print("The installer build is for Windows; Mac and Linux binaries come later.", file=sys.stderr)
        return 2
    if not args.free and pro_source() is None:
        log("PRO PACKAGE MISSING: %s is not in this checkout. The signed installer ships Trigami Pro compiled in; build from the "
            "private repository, or pass --free for a Free-only exe." % (PRIVATE / PRO_PACKAGE))
        return 1
    bad = licensing_problems(qa=args.qa_test_keys, required=licensing_required())
    if bad:
        for b in bad:
            log("LICENSING CHECK FAILED: " + b)
        return 1
    if not args.qa_test_keys:
        return _build(args, qa=False)
    original = BUILDFLAGS.read_text(encoding="utf-8")
    write_test_key_flag(True)
    try:
        log("QA build: test license keys are honored in this build (not for release)")
        return _build(args, qa=True)
    finally:
        BUILDFLAGS.write_text(original, encoding="utf-8")


def _build(args, qa: bool) -> int:
    if args.clean:
        for d in (BUILD_DIR, DIST_DIR):
            shutil.rmtree(d, ignore_errors=True)
    # Build 83 review: an old latest.json never survives into a build that fails before writing its own.
    (DIST_DIR / "latest.json").unlink(missing_ok=True)
    info: dict = {"version": read_version(), "build": read_build(), "backend": args.backend, "qa": qa,
                  "pro": not getattr(args, "free", False) and pro_source() is not None}
    if args.skip_exe:
        exe = DIST_DIR / EXE_NAME
        if not exe.is_file():
            log("--skip-exe but dist/trigami.exe does not exist")
            return 1
    else:
        exe = build_exe(args.backend, args.jobs, pro=not args.free)
        if exe is None and args.backend == "nuitka" and not args.no_fallback:
            log("falling back to PyInstaller")
            info["backend"] = "pyinstaller"
            exe = build_exe("pyinstaller", None, pro=not args.free)
        if exe is None:
            return 1
    setup = None
    if not args.no_installer:
        try:
            info["bundled_tools"] = bundled_tools.ensure_tools(log=log)
        except (bundled_tools.ToolError, OSError) as e:
            log("bundled tools failed: %s" % e)
            return 1
    info["exe_signing"] = sign(exe)
    info["exe"] = file_info(exe)
    helper = None if getattr(args, "free", False) else build_admin_helper()  # a --free build ships no admin helper (a Pro feature)
    if helper is None and not getattr(args, "free", False):
        return 1
    if helper is not None:
        info["admin_helper_signing"] = sign(helper)
        info["admin_helper"] = file_info(helper)
    if not args.no_installer:
        setup, state = build_installer(exe, args.iscc, helper)
        info["installer_signing"] = state
        if setup:
            info["installer"] = file_info(setup)
    DIST_DIR.mkdir(exist_ok=True)
    audit = audit_stage(exe, setup, bundled_tools.BUNDLED_DIR if setup else None, helper=helper)
    if audit is not None:
        info["signature_audit"] = dict(audit.counts(), result="pass" if audit.ok else "fail",
                                       expected_signer=audit.expected_signer, report="SIGNATURE-AUDIT.txt",
                                       files_detail=[{"file": r.label, "status": r.status, "verdict": r.verdict,
                                                      "signer": r.signer, "sha256": r.sha256} for r in audit.rows])
    else:
        info["signature_audit"] = {"result": "error"}
    if setup and audit is not None and audit.ok:
        try:  # build 83: the update manifest, only for a signed installer whose audit passed
            write_latest_json(setup, info["version"], info["build"], read_release_date(), NOTES_DIR,
                              DIST_DIR / "latest.json")
            info["latest_json"] = file_info(DIST_DIR / "latest.json")
        except Exception as e:  # invalid manifest or trigami.update missing: the build fails
            log("latest.json failed: %s" % e)
            return 1
    sums = [info[k] for k in ("installer", "latest_json", "exe", "admin_helper") if k in info]
    (DIST_DIR / "SHA256SUMS.txt").write_text("".join("%s *%s\n" % (i["sha256"], i["file"]) for i in sums), encoding="utf-8")
    (DIST_DIR / "BUILD-INFO.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    log("done: " + json.dumps({k: v for k, v in info.items() if k != "signature_audit"}))
    if audit is None or not audit.ok:
        log("SIGNATURE AUDIT FAILED: the files above are neither validly signed nor in packaging/signature_allowlist.json")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
