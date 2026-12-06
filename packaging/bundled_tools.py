"""The third-party tools the installer bundles (build 38a): MinGit and ripgrep.

`packaging/build.py` calls `ensure_tools()` before it compiles the installer. Each tool is pinned here by
version, URL and SHA-256. The archive is downloaded into a git-ignored folder, its SHA-256 is checked against the
pin (the build FAILS on a mismatch; nothing unverified is ever extracted), and it is extracted to
`packaging/tools/bundled/<name>/`. `trigami.iss` copies those folders to `{app}\\tools\\<name>`.

To update a tool: take the new version's URL and SHA-256 from the release page (GitHub shows the SHA-256 of every
release asset; ripgrep also publishes a `.sha256` file), download it yourself and compare, change the pin below,
regenerate the unsigned-file allowlist (`python packaging/signature_audit.py --generate-allowlist`) and review the
diff of `packaging/signature_allowlist.json` before committing. See docs/PACKAGING.md.

Plain standard library only; the download function is injectable so tests never touch the network.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUNDLED_DIR = HERE / "tools" / "bundled"  # git-ignored (packaging/tools/ is)

PINS = (
    {
        "name": "mingit",
        "label": "MinGit (Git for Windows, 64-bit)",
        "version": "2.56.0.4",
        "url": "https://github.com/git-for-windows/git/releases/download/v2.56.0.windows.4/MinGit-2.56.0.4-64-bit.zip",
        "sha256": "e3bf78351fe777fba47ddee5950082f8a98bb0f02604fdc7ba3ee2cb68ffa877",
        "strip": "",       # the archive has no top folder: files go straight into bundled/mingit
        "only": None,      # extract everything
    },
    {
        "name": "ripgrep",
        "label": "ripgrep",
        "version": "15.2.0",
        "url": "https://github.com/BurntSushi/ripgrep/releases/download/15.2.0/ripgrep-15.2.0-x86_64-pc-windows-msvc.zip",
        "sha256": "71b2fef860abe467217a538ff31de02f5258807c0129f771846f87bd029aafc5",
        "strip": "ripgrep-15.2.0-x86_64-pc-windows-msvc/",  # drop the top folder
        "only": ("rg.exe", "COPYING", "LICENSE-MIT", "UNLICENSE", "README.md"),  # program and license files only
    },
)


class ToolError(Exception):
    """A bundled tool could not be fetched or did not match its pin; the build stops."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "trigami-build"})
    with urllib.request.urlopen(req, timeout=300) as r, Path(dest).open("wb") as f:
        shutil.copyfileobj(r, f)


def safe_members(names: list[str], strip: str = "", only: tuple | None = None) -> list[tuple[str, str]]:
    """(archive name, relative target) pairs. Names that are absolute or climb out (`..`) raise ToolError;
    folders are skipped; `strip` is removed from the front and names outside it are skipped; `only` keeps just
    those names (after stripping)."""
    out: list[tuple[str, str]] = []
    for name in names:
        if name.endswith("/"):
            continue
        norm = name.replace("\\", "/")
        parts = norm.split("/")
        if norm.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
            raise ToolError("unsafe path in archive: %r" % name)
        rel = norm
        if strip:
            if not norm.startswith(strip):
                continue
            rel = norm[len(strip):]
        if only is not None and rel not in only:
            continue
        out.append((name, rel))
    return out


def _marker(root: Path, pin: dict) -> Path:
    return root / "_pins" / (pin["name"] + ".json")


def _is_current(root: Path, pin: dict) -> bool:
    try:
        data = json.loads(_marker(root, pin).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return data.get("sha256") == pin["sha256"] and (root / pin["name"]).is_dir()


def ensure_tool(pin: dict, root: Path = BUNDLED_DIR, fetch=download, log=print) -> Path:
    """Make `root/<name>` hold the verified extraction of the pinned archive and return that folder."""
    root = Path(root)
    target = root / pin["name"]
    if _is_current(root, pin):
        log("bundled %s %s: up to date" % (pin["name"], pin["version"]))
        return target
    cache = root / "_downloads"
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / Path(pin["url"]).name
    if not archive.is_file() or sha256_file(archive) != pin["sha256"]:
        log("bundled %s %s: downloading %s" % (pin["name"], pin["version"], pin["url"]))
        fetch(pin["url"], archive)
    got = sha256_file(archive)
    if got != pin["sha256"]:
        archive.unlink()  # never keep (or extract) a file that does not match
        raise ToolError("%s: SHA-256 mismatch for %s: expected %s, got %s. Nothing was extracted."
                        % (pin["name"], pin["url"], pin["sha256"], got))
    log("bundled %s %s: SHA-256 verified (%s)" % (pin["name"], pin["version"], got))
    staging = root / (pin["name"] + ".new")
    shutil.rmtree(staging, ignore_errors=True)
    with zipfile.ZipFile(archive) as z:
        members = safe_members(z.namelist(), pin.get("strip", ""), pin.get("only"))
        if not members:
            raise ToolError("%s: the archive held none of the expected files" % pin["name"])
        for name, rel in members:
            dest = staging / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(name) as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
    shutil.rmtree(target, ignore_errors=True)
    staging.rename(target)
    _marker(root, pin).parent.mkdir(parents=True, exist_ok=True)
    _marker(root, pin).write_text(json.dumps({"sha256": pin["sha256"], "version": pin["version"], "url": pin["url"]},
                                             indent=2), encoding="utf-8")
    return target


def ensure_tools(root: Path = BUNDLED_DIR, pins=PINS, fetch=download, log=print) -> list[dict]:
    """Fetch, verify and extract every pinned tool. Returns [{name, version, url, sha256}] for BUILD-INFO.json."""
    out = []
    for pin in pins:
        ensure_tool(pin, root, fetch, log)
        out.append({k: pin[k] for k in ("name", "version", "url", "sha256")})
    return out
