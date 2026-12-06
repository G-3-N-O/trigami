"""Per-user installs of the build tools (build 38a): no administrator prompt, ever.

Setting "Install new tools for" = "Just me" (the default) puts the tools in the person's own profile:

  .NET 8 SDK  Microsoft's official dotnet-install.ps1, its Authenticode signature checked (Valid, signed by Microsoft)
              before it runs, into %LOCALAPPDATA%\\Microsoft\\dotnet.
  Node.js     the official LTS zip from nodejs.org, its SHA-256 checked against that release's SHASUMS256.txt, into
              %LOCALAPPDATA%\\Programs\\Trigami Tools\\node.
  Git         portable MinGit from the git-for-windows release, its SHA-256 checked, into ...\\Trigami Tools\\git.
  uv          Astral's uv (uv.exe, uvx.exe) from the official astral-sh/uv GitHub release zip, its SHA-256 checked against the
              published .sha256 file, into ...\\Trigami Tools\\uv (MCP servers such as fetch, git and time run through uvx).
              UV_ID is a pseudo id handled by install(), not a winget package.
  others      winget with --scope user, when the package has a per-user installer (otherwise it needs "Everyone on this PC").

Everything that touches the network or the machine is injected through `Deps`, so the tests run offline. Nothing here
runs a downloaded file before its signature or hash was checked, every download goes into a fresh empty folder, and a zip
entry that would land outside the target folder refuses the whole zip.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

DOTNET_SCRIPT_URL = "https://dot.net/v1/dotnet-install.ps1"
NODE_INDEX_URL = "https://nodejs.org/dist/index.json"
NODE_DIST = "https://nodejs.org/dist"
GIT_RELEASE_URL = "https://api.github.com/repos/git-for-windows/git/releases/latest"
UV_RELEASE_URL = "https://github.com/astral-sh/uv/releases/latest/download"
SIGNER_MARKER = "O=Microsoft Corporation"
NO_APPLICABLE_INSTALLER = 0x8A150010  # winget: no installer for this scope / architecture
WINGET_USER_FLAGS = ("-e", "--silent", "--accept-source-agreements", "--accept-package-agreements", "--disable-interactivity",
                     "--scope", "user")
INSTALL_TIMEOUT_S = 20 * 60
MAX_DOWNLOAD = 400 * 1024 * 1024
NEEDS_MACHINE = "needs Everyone on this PC"

# package id -> the tool it provides (the ids stack.PACKAGES may install)
DOTNET_ID, NODE_ID, INNO_ID = "Microsoft.DotNet.SDK.8", "OpenJS.NodeJS.LTS", "JRSoftware.InnoSetup"
UV_ID = "astral-sh.uv"  # not a winget id: install() downloads the official zip itself


# ---- where things go ----------------------------------------------------------------------------------------------
def _local(environ=None) -> Path | None:
    env = os.environ if environ is None else environ
    v = env.get("LOCALAPPDATA")
    return Path(v) if v else None


def tools_root(environ=None) -> Path | None:
    local = _local(environ)
    return local / "Programs" / "Trigami Tools" if local else None


def dotnet_dir(environ=None) -> Path | None:
    local = _local(environ)
    return local / "Microsoft" / "dotnet" if local else None


def node_dir(environ=None) -> Path | None:
    root = tools_root(environ)
    return root / "node" if root else None


def git_dir(environ=None) -> Path | None:
    root = tools_root(environ)
    return root / "git" if root else None


def uv_dir(environ=None) -> Path | None:
    root = tools_root(environ)
    return root / "uv" if root else None


def per_user_homes(environ=None) -> list[Path]:
    """Folders outside AppData\\Local\\Programs that a per-user install may use as a tool folder (toolfolders accepts
    exactly these, nothing else under the profile)."""
    d = dotnet_dir(environ)
    return [d] if d else []


def known_paths(tool: str, environ=None) -> list[str]:
    """Where a tool is when it was installed for this user (stack.find_tool looks here too)."""
    out = {
        "dotnet": [dotnet_dir(environ), "dotnet.exe"],
        "node": [node_dir(environ), "node.exe"],
        "npm": [node_dir(environ), "npm.cmd"],
        "git": [git_dir(environ), "cmd/git.exe"],
        "uv": [uv_dir(environ), "uv.exe"],
        "uvx": [uv_dir(environ), "uvx.exe"],
    }.get(tool)
    if not out or out[0] is None:
        return []
    return [str(out[0] / out[1])]


def path_folders(environ=None, exists=os.path.isdir) -> list[str]:
    """The per-user tool folders that exist, for a command's PATH."""
    cands = []
    for d in (dotnet_dir(environ), node_dir(environ), uv_dir(environ)):
        if d is not None:
            cands.append(d)
    g = git_dir(environ)
    if g is not None:
        cands.append(g / "cmd")
    return [str(c) for c in cands if exists(str(c))]


def command_env(environ=None, exists=os.path.exists) -> dict[str, str]:
    """Extra variables for project commands when a per-user .NET is there: DOTNET_ROOT and the telemetry opt-out. Nothing
    otherwise (a machine-wide .NET finds itself)."""
    d = dotnet_dir(environ)
    if d is not None and exists(str(d / "dotnet.exe")):
        return {"DOTNET_ROOT": str(d), "DOTNET_CLI_TELEMETRY_OPTOUT": "1"}
    return {}


# ---- injectable pieces --------------------------------------------------------------------------------------------
# Hosts a download may be redirected to: the vendors and their known download CDNs. Anything else is refused.
REDIRECT_HOST_SUFFIXES = (
    "microsoft.com", "dot.net", "azureedge.net", "windows.net", "nodejs.org",
    "github.com", "githubusercontent.com", "githubassets.com",
)


def redirect_allowed(url: str) -> bool:
    """True for an https url on a vendor or CDN host from the list above."""
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() != "https" or not host:
        return False
    return any(host == s or host.endswith("." + s) for s in REDIRECT_HOST_SUFFIXES)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses a redirect to plain http or to a host outside the vendor/CDN list."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not redirect_allowed(newurl):
            raise OSError("the download was redirected somewhere that is not allowed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_SafeRedirect)


def _http_get(url: str, timeout: float = 60.0, opener=None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Trigami", "Accept": "*/*"})
    with (opener or _opener()).open(req, timeout=timeout) as r:  # noqa: S310 (fixed https urls above)
        return r.read(MAX_DOWNLOAD + 1)


def _download(url: str, dest: Path) -> None:
    if not url.lower().startswith("https://"):
        raise OSError("only https downloads are allowed")
    data = _http_get(url, 600.0)
    if len(data) > MAX_DOWNLOAD:
        raise OSError("the download is too large")
    dest.write_bytes(data)


def _hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _run(argv: list[str], timeout: float, on_line: Callable[[str], None], is_canceled=None) -> int | None:
    from .stack import run_winget  # the same streaming runner (kills on timeout or cancel)
    return run_winget(argv, timeout, on_line, is_canceled)


def _signature(path: Path, run=None) -> tuple[str, str]:
    """(status, signer subject) of a file from Get-AuthenticodeSignature."""
    out: list[str] = []
    quoted = str(path).replace("'", "''")
    script = (f"$s = Get-AuthenticodeSignature -LiteralPath '{quoted}'; "
              "Write-Output ('STATUS=' + $s.Status); "
              "if ($s.SignerCertificate) { Write-Output ('SUBJECT=' + $s.SignerCertificate.Subject) }")
    argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
    (run or _run)(argv, 120, out.append)
    status = subject = ""
    for line in out:
        line = line.strip()
        if line.startswith("STATUS="):
            status = line[7:]
        elif line.startswith("SUBJECT="):
            subject = line[8:]
    return status, subject


@dataclass
class Deps:
    """Everything outside the process. Tests replace these."""
    get: Callable[[str], bytes] = _http_get          # small documents (index.json, SHASUMS256.txt, release json)
    download: Callable[[str, Path], None] = _download
    hasher: Callable[[Path], str] = _hash
    run: Callable[..., int | None] = _run            # (argv, timeout, on_line, is_canceled=None) -> exit code
    signature: Callable[[Path], tuple[str, str]] = _signature
    mkdtemp: Callable[[], Path] = lambda: Path(tempfile.mkdtemp(prefix="trigami-dl-"))
    which: Callable[[str], str | None] = shutil.which
    bundled_git: Callable[[], Path | None] = lambda: None  # a MinGit zip shipped inside the installer, when there is one


@dataclass
class Result:
    ok: bool
    why: str = ""
    needs_machine: bool = False  # the package cannot be installed per user: only "Everyone on this PC" can do it


def _fail(why: str, needs_machine: bool = False) -> Result:
    return Result(False, why, needs_machine)


# ---- safe unzip ---------------------------------------------------------------------------------------------------
def safe_extract(zip_path: Path, target: Path) -> None:
    """Extract, refusing the whole zip when an entry is an absolute path, has `..` or would land outside `target`."""
    target = Path(target)
    root = os.path.realpath(target)
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or ".." in name.split("/"):
                raise OSError(f"the zip has an unsafe entry ({name[:80]})")
            dest = os.path.realpath(os.path.join(root, name))
            if dest != root and not dest.startswith(root + os.sep):
                raise OSError(f"the zip has an unsafe entry ({name[:80]})")
        z.extractall(target)


class SwapError(OSError):
    """A swap that did not complete; the message is plain text for the person."""


def _swap_in(extracted: Path, final: Path, expect: str = "") -> None:
    """Put the freshly extracted folder at `final`, replacing a previous copy. Success means `expect` (a path relative
    to `final`) exists afterward; otherwise the old copy is put back and SwapError is raised."""
    final = Path(final)
    final.parent.mkdir(parents=True, exist_ok=True)
    old = final.with_name(final.name + ".old")
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
        if old.exists():
            raise SwapError(f"close programs using {final.name} and try again")
    had_old = final.exists()
    if had_old:
        try:
            os.replace(str(final), str(old))
        except OSError:
            raise SwapError(f"close programs using {final.name} and try again") from None
    try:
        shutil.move(str(extracted), str(final))
        if expect and not (final / expect).exists():
            raise SwapError(f"{final.name} did not install correctly")
    except Exception as exc:
        shutil.rmtree(final, ignore_errors=True)
        if had_old:
            try:
                os.replace(str(old), str(final))
            except OSError:
                pass
        if isinstance(exc, SwapError):
            raise
        raise SwapError(f"{final.name} could not be installed; the previous copy was kept") from None
    if had_old:
        shutil.rmtree(old, ignore_errors=True)


def _clean(tmp: Path | None) -> None:
    if tmp is not None:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- .NET ---------------------------------------------------------------------------------------------------------
def install_dotnet(emit: Callable[[str], None] = lambda t: None, deps: Deps | None = None, environ=None,
                   is_canceled=None) -> Result:
    d = deps or Deps()
    target = dotnet_dir(environ)
    if target is None:
        return _fail("this account has no per-user program folder")
    tmp = None
    try:
        tmp = d.mkdtemp()
        script = tmp / "dotnet-install.ps1"
        emit("Downloading Microsoft's .NET installer script...")
        d.download(DOTNET_SCRIPT_URL, script)
        status, subject = d.signature(script)
        if status != "Valid" or SIGNER_MARKER not in subject:
            return _fail("the .NET installer script is not signed by Microsoft (its signature is "
                         f"{status or 'missing'}), so it was not run")
        emit("The script is signed by Microsoft. Installing .NET 8 for you only...")
        seen: list[str] = []

        def on_line(line: str) -> None:
            text = str(line).replace("\r", " ").strip()
            if re.search(r"[A-Za-z0-9]{2}", text):
                seen.append(text)
                emit(text[:200])

        argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-Channel", "8.0", "-InstallDir", str(target), "-NoPath"]
        code = d.run(argv, INSTALL_TIMEOUT_S, on_line) if is_canceled is None else d.run(argv, INSTALL_TIMEOUT_S, on_line, is_canceled)
        if code is None:
            return _fail("the .NET install took too long and was stopped")
        if code != 0:
            return _fail(f"the .NET installer stopped with an error (exit code {code & 0xFFFFFFFF:#x})")
        if not (target / "dotnet.exe").exists():
            return _fail("the .NET installer finished but dotnet.exe is not there")
        return Result(True)
    except (OSError, ValueError) as exc:
        return _fail(f"the .NET download or install failed ({type(exc).__name__})")
    finally:
        _clean(tmp)


# ---- Node.js ------------------------------------------------------------------------------------------------------
def latest_node_lts(index_text: str) -> str:
    """The newest LTS version string ("v22.11.0") that has a win-x64 zip, from nodejs.org/dist/index.json."""
    rows = json.loads(index_text)
    for row in rows:  # newest first
        if row.get("lts") and "win-x64-zip" in (row.get("files") or []):
            return str(row["version"])
    raise ValueError("no LTS version with a Windows zip was listed")


def parse_shasums(text: str, filename: str) -> str:
    for line in text.splitlines():
        m = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(\S+)", line.strip())
        if m and m.group(2) == filename:
            return m.group(1).lower()
    return ""


def install_node(emit: Callable[[str], None] = lambda t: None, deps: Deps | None = None, environ=None,
                 is_canceled=None) -> Result:
    d = deps or Deps()
    final = node_dir(environ)
    if final is None:
        return _fail("this account has no per-user program folder")
    tmp = None
    try:
        version = latest_node_lts(d.get(NODE_INDEX_URL).decode("utf-8", "replace"))
        if not re.fullmatch(r"v\d+\.\d+\.\d+", version):
            return _fail("the Node.js version list had an unexpected entry")
        name = f"node-{version}-win-x64.zip"
        sums = d.get(f"{NODE_DIST}/{version}/SHASUMS256.txt").decode("utf-8", "replace")
        want = parse_shasums(sums, name)
        if not want:
            return _fail("the Node.js checksum list does not mention the download, so it was not installed")
        tmp = d.mkdtemp()
        archive = tmp / name
        emit(f"Downloading Node.js {version} (the LTS release)...")
        d.download(f"{NODE_DIST}/{version}/{name}", archive)
        if d.hasher(archive).lower() != want:
            return _fail("the Node.js download does not match its published checksum, so it was not installed")
        emit("Checksum matches. Unpacking Node.js for you only...")
        out = tmp / "out"
        out.mkdir()
        safe_extract(archive, out)
        inner = out / f"node-{version}-win-x64"
        if not (inner / "node.exe").exists():
            return _fail("the Node.js download did not contain node.exe")
        _swap_in(inner, final, "node.exe")
        return Result(True)
    except SwapError as exc:
        return _fail(str(exc))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        return _fail(f"the Node.js download or install failed ({type(exc).__name__})")
    finally:
        _clean(tmp)


# ---- uv (Astral) --------------------------------------------------------------------------------------------------
def uv_asset_name(machine: str | None = None) -> str:
    """The Windows zip for this processor: ARM64 gets the aarch64 build, everything else x86-64."""
    m = (platform.machine() if machine is None else machine).lower()
    return "uv-aarch64-pc-windows-msvc.zip" if m in ("arm64", "aarch64") else "uv-x86_64-pc-windows-msvc.zip"


def install_uv(emit: Callable[[str], None] = lambda t: None, deps: Deps | None = None, environ=None,
               is_canceled=None, machine: str | None = None) -> Result:
    d = deps or Deps()
    final = uv_dir(environ)
    if final is None:
        return _fail("this account has no per-user program folder")
    tmp = None
    try:
        name = uv_asset_name(machine)
        url = f"{UV_RELEASE_URL}/{name}"
        if not redirect_allowed(url):
            return _fail("the uv download address is not on the allowed list")
        sums = d.get(url + ".sha256").decode("utf-8", "replace")
        want = parse_shasums(sums, name)
        if not want:
            return _fail("the uv checksum file does not mention the download, so it was not installed")
        tmp = d.mkdtemp()
        archive = tmp / name
        emit("Downloading uv (the Python tool runner)...")
        d.download(url, archive)
        if d.hasher(archive).lower() != want:
            return _fail("the uv download does not match its published checksum, so it was not installed")
        emit("Checksum matches. Unpacking uv for you only...")
        out = tmp / "out"
        out.mkdir()
        safe_extract(archive, out)
        if not (out / "uv.exe").exists() or not (out / "uvx.exe").exists():
            return _fail("the uv download did not contain uv.exe and uvx.exe")
        _swap_in(out, final, "uvx.exe")
        return Result(True)
    except SwapError as exc:
        return _fail(str(exc))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        return _fail(f"the uv download or install failed ({type(exc).__name__})")
    finally:
        _clean(tmp)


# ---- Git (MinGit) -------------------------------------------------------------------------------------------------
def pick_mingit(release: dict) -> tuple[str, str, str]:
    """(download url, file name, sha256) of the 64-bit MinGit zip in a git-for-windows release. The hash comes from the
    asset's published digest, else from the release notes table."""
    body = str(release.get("body") or "")
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        if re.fullmatch(r"MinGit-[\d.]+(?:\(\d+\))?-64-bit\.zip", name):
            digest = str(asset.get("digest") or "")
            sha = digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else ""
            if not sha:
                m = re.search(re.escape(name) + r"\s*\|\s*([0-9a-fA-F]{64})", body)
                sha = m.group(1).lower() if m else ""
            return str(asset.get("browser_download_url") or ""), name, sha
    raise ValueError("no 64-bit MinGit zip in the release")


def install_git(emit: Callable[[str], None] = lambda t: None, deps: Deps | None = None, environ=None,
                is_canceled=None) -> Result:
    """The one place Git is installed per user. A MinGit zip bundled with the installer (deps.bundled_git) is used first,
    with no download."""
    d = deps or Deps()
    final = git_dir(environ)
    if final is None:
        return _fail("this account has no per-user program folder")
    tmp = None
    try:
        tmp = d.mkdtemp()
        archive = None
        bundled = d.bundled_git()
        if bundled is not None and Path(bundled).is_file():
            archive = tmp / "mingit.zip"
            shutil.copyfile(bundled, archive)
            emit("Unpacking the Git that came with Trigami...")
        else:
            release = json.loads(d.get(GIT_RELEASE_URL).decode("utf-8", "replace"))
            url, name, want = pick_mingit(release)
            if not want or not url.startswith("https://"):
                return _fail("the Git release does not publish a checksum for MinGit, so it was not installed")
            archive = tmp / name
            emit("Downloading portable Git (MinGit)...")
            d.download(url, archive)
            if d.hasher(archive).lower() != want:
                return _fail("the Git download does not match its published checksum, so it was not installed")
            emit("Checksum matches. Unpacking Git for you only...")
        out = tmp / "out"
        out.mkdir()
        safe_extract(archive, out)
        if not (out / "cmd" / "git.exe").exists():
            return _fail("the Git download did not contain git.exe")
        _swap_in(out, final, "cmd/git.exe")
        return Result(True)
    except SwapError as exc:
        return _fail(str(exc))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        return _fail(f"the Git download or install failed ({type(exc).__name__})")
    finally:
        _clean(tmp)


# ---- winget with --scope user -------------------------------------------------------------------------------------
def install_winget_user(pid: str, emit: Callable[[str], None] = lambda t: None, deps: Deps | None = None,
                        is_canceled=None) -> Result:
    d = deps or Deps()
    if d.which("winget") is None:
        return _fail("winget (the Windows package installer) was not found on this computer")
    argv = ["winget", "install", "--id", pid, *WINGET_USER_FLAGS]
    seen: list[str] = []

    def on_line(line: str) -> None:
        text = str(line).replace("\r", " ").strip()
        if re.search(r"[A-Za-z0-9]{2}", text):
            seen.append(text)
            emit(text[:200])

    try:
        code = d.run(argv, INSTALL_TIMEOUT_S, on_line) if is_canceled is None else d.run(argv, INSTALL_TIMEOUT_S, on_line, is_canceled)
    except (OSError, ValueError):
        return _fail("winget could not be started")
    if code is None:
        return _fail("the install took too long and was stopped")
    c = code & 0xFFFFFFFF
    if code == 0 or c in (0x8A150061, 0x8A15002B):
        return Result(True)
    if c == NO_APPLICABLE_INSTALLER or "no applicable installer" in " ".join(seen[-6:]).lower():
        return _fail(f"it has no installer for a single user, so it {NEEDS_MACHINE}", needs_machine=True)
    return _fail(f"winget stopped with an error (exit code {c:#x})")


# ---- the dispatcher -----------------------------------------------------------------------------------------------
def install(pid: str, emit: Callable[[str], None] = lambda t: None, deps: Deps | None = None, environ=None,
            is_canceled=None) -> Result:
    """Install one package from stack.PACKAGES for this user only. Never raises."""
    try:
        if pid == DOTNET_ID:
            return install_dotnet(emit, deps, environ, is_canceled)
        if pid == NODE_ID:
            return install_node(emit, deps, environ, is_canceled)
        if pid == UV_ID:
            return install_uv(emit, deps, environ, is_canceled)
        if pid == INNO_ID:
            return install_winget_user(pid, emit, deps, is_canceled)
    except Exception as exc:  # a bug here must not stop the run
        return _fail(f"the per-user install failed ({type(exc).__name__})")
    return _fail("that package is not on the list Trigami may install")
