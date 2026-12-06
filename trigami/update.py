"""Build 83 (1.19.0): the update check and one-click update, the core. No web or UI code here.

What this file does, in order of use:
  1. `manifest_url()` / `allowed_origin()`: where the update information comes from (trigami.dev only; a test hook that
     is ignored in a packaged build).
  2. `fetch()` / `check()`: one small GET of `latest.json`, parsed and validated by `parse_manifest()`.
  3. `download()`: the installer into a fresh private folder under the config home, exact size, deadline, cancel.
  4. `verify()`: opens the file with a deny-write/delete handle, hashes the whole file through it, checks the Authenticode
     signature (publisher identity, not a thumbprint) and the version. The handle is kept in a `LockedInstaller`.
  5. `launch()`: starts ONE helper PowerShell process that waits for this app to exit, re-checks the same bytes and runs
     the installer silently, then starts Trigami again. The app exits right after.
  6. `finish_pending()`: at the next start, records whether the update worked.

2.0.0 (B3): when trigami.dev cannot be reached or has no valid `latest.json`, `check()` asks the GitHub Releases mirror
(`github_api_url()`, the public repository named by GITHUB_OWNER / GITHUB_REPO) and builds the same Manifest from the
release (`parse_github_release()`). A GitHub manifest is downloaded from github.com and goes through exactly the same
size, SHA-256 and publisher-signature checks in `verify()` and in the helper before anything runs. trigami.dev's own
`latest.json` may also name the GitHub release asset as its `url`, or redirect a trigami.dev download link to it (the
site is static hosting); the hash still comes from trigami.dev and the signature check is unchanged.

Every function that touches the network, PowerShell, the registry or other processes takes an injectable dependency so
tests never need the real thing. The text of every decision is in docs/guide/updates.md. Nothing here is told to the model.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import urljoin, urlsplit

from . import brand, config, frozen

log = logging.getLogger("trigami.update")

# ---- constants (build 83) -------------------------------------------------------------------------------------------
PRODUCTION_URL = "https://trigami.dev/update/latest.json"
HOST = "trigami.dev"
DOWNLOAD_PAGE = "https://trigami.dev/download"  # fixed; never taken from the manifest

MANIFEST_MAX = 64 * 1024
NOTES_MAX = 4000
INSTALLER_MAX = 400 * 1024 * 1024
CHECK_TIMEOUT = 15
READ_TIMEOUT = 60
DOWNLOAD_DEADLINE = 45 * 60
MAX_REDIRECTS = 3

PUBLISHER = "G3NO SYSTEMS, LLC"
IDENTITY_EKUS = ("1.3.6.1.4.1.311.97.214356481.642034722.90935431.888334126",)
CODE_SIGNING_EKU = "1.3.6.1.5.5.7.3.3"
ISSUER_PREFIX = "Microsoft ID Verified CS"

STATE_FILE = "gui-update.json"  # build 83 review: a "gui*" name directly in the config home is already write-protected from runs (guard.is_config_path)
UPDATES_DIR = "gui-updates"  # build 83 review: the same protection covers this folder itself (its contents are re-hashed before launch)
APP_ID = "{6F1B3D5E-7C41-4A9B-9B0A-3D2E8A5C7F10}"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall" + "\\" + APP_ID + "_is1"

# ---- GitHub Releases mirror (2.0.0, B3) ----------------------------------------------------------------------------------
# The public repository (planner, 2026-12-03). Setting the owner to the placeholder "OWNER" switches the mirror off: no
# request then ever goes to GitHub.
GITHUB_OWNER = "G-3-N-O"
GITHUB_REPO = "trigami"
GITHUB_API_HOST = "api.github.com"
GITHUB_HOST = "github.com"
GITHUB_ASSET_HOSTS = ("objects.githubusercontent.com", "release-assets.githubusercontent.com")
GITHUB_MAX = 256 * 1024  # the release JSON (assets list and notes) is larger than latest.json
_GH_NAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9_])?")
_GH_BUILD_RE = re.compile(r"(?im)^[ \t]*build[ \t]*[:=][ \t]*([0-9]{1,6})[ \t]*$")
_GH_SHA_RE = re.compile(r"(?im)^[ \t]*sha-?256[ \t]*[:=][ \t]*([0-9a-fA-F]{64})[ \t]*$")
_GH_MIN_RE = re.compile(r"(?im)^[ \t]*min(?:imum)?[ _]version[ \t]*[:=][ \t]*([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})[ \t]*$")
_GH_TAG_RE = re.compile(r"v?([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})")
SOURCE_SITE = "site"
SOURCE_GITHUB = "github"

URL_ENV = "TRIGAMI_UPDATE_URL"
PRETEND_ENV = "TRIGAMI_UPDATE_PRETEND_VERSION"
PENDING_FRESH_SECONDS = 3600  # a pending folder younger than this is kept when a new download starts
INSTALL_WAIT_SECONDS = 35 * 60  # a pending update this young with no result file may still be running

# The plain reasons (design section 7). The UI shows them as "The update was not installed: {reason}. Nothing was changed."
R_CHECKSUM = "the download did not match its checksum"
R_NOT_SIGNED = "the file is not signed by G3NO SYSTEMS, LLC"
R_BAD_SIGNATURE = "the signature is not valid"
R_NOT_NEWER = "the installer is not a newer version"
R_TOO_BIG = "the download was larger than expected"
R_UNFINISHED = "the download did not finish"
R_UNREACHABLE = "trigami.dev could not be reached"
R_BAD_INFO = "the update information from trigami.dev was not valid"
R_CANCELED = "the download was canceled"
R_NOT_STARTED = "the installer could not be started"
R_NOT_INSTALLER = "the file is not a Trigami installer"
# Build 83 security review: the same signing identity also signs trigami.exe itself and other G3NO SYSTEMS products, so the
# installer's own signed version resource must also say it is the Trigami installer.
PRODUCT_NAME = "Trigami"
INSTALLER_DESCRIPTION = "Trigami Setup"

_VERSION_RE = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")
_PRETEND_RE = re.compile(r"([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})\+([0-9]{1,6})")
_SHA_RE = re.compile(r"[0-9a-fA-F]{64}")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_PATH_RE = re.compile(r"/download/Trigami-Setup-([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})\.exe")


class ManifestError(ValueError):
    """The update information is not usable. `reason` is for the log, never shown as a failure on screen."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class UpdateError(Exception):
    """The update did not go ahead. `reason` is one of the plain sentences above."""

    def __init__(self, reason: str, *, canceled: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.canceled = canceled


# ---- the running version ----------------------------------------------------------------------------------------------
def current_version() -> tuple[str, str]:
    """(version, build) of this Trigami. Test-only: TRIGAMI_UPDATE_PRETEND_VERSION=1.18.9+80 makes it read as that, but
    never in a packaged build."""
    if not frozen.is_frozen():
        m = _PRETEND_RE.fullmatch((os.environ.get(PRETEND_ENV) or "").strip())
        if m:
            return m.group(1), str(int(m.group(2)))
    from . import __version__
    return __version__, str(brand.BUILD)


def _tuple(version: str, build) -> tuple[int, int, int, int]:
    a, b, c = (int(x) for x in version.split("."))
    return a, b, c, int(build)


def is_newer(version: str, build, cur_version: str, cur_build) -> bool:
    """True when (version, build) is later than (cur_version, cur_build); compared as (major, minor, patch, build)."""
    try:
        return _tuple(version, build) > _tuple(cur_version, cur_build)
    except (ValueError, TypeError, AttributeError):
        return False


# ---- address ----------------------------------------------------------------------------------------------------------
def manifest_url() -> tuple[str, bool]:
    """(url, test_mode). A packaged build ALWAYS uses the production address. From source, TRIGAMI_UPDATE_URL may point at
    https://<any host>/... or http:// to 127.0.0.1, localhost or [::1]; anything else is ignored. No other override exists."""
    if frozen.is_frozen():
        return PRODUCTION_URL, False
    raw = (os.environ.get(URL_ENV) or "").strip()
    if not raw or any(ord(c) < 33 or ord(c) == 127 or c == "\\" for c in raw):
        return PRODUCTION_URL, False
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        _ = parts.port
    except ValueError:
        return PRODUCTION_URL, False
    if parts.username is not None or parts.password is not None or "@" in parts.netloc or not host:
        return PRODUCTION_URL, False
    if parts.scheme == "https":
        return raw, True
    if parts.scheme == "http" and (host in ("127.0.0.1", "localhost", "::1")):
        return raw, True
    return PRODUCTION_URL, False


def _origin(url: str):
    """(scheme, host, port) of a URL, or None when it has userinfo, odd characters or a bad port."""
    if not isinstance(url, str) or not url or len(url) > 2048:
        return None
    if any(ord(c) < 33 or ord(c) == 127 or c == "\\" for c in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or "@" in parts.netloc or not parts.hostname:
        return None
    port = port if port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname.lower(), port


def allowed_origin(url: str, test_mode: bool, manifest_url: str = PRODUCTION_URL) -> bool:
    """Production: https, host exactly trigami.dev, no userinfo, port 443. Test mode: the same scheme, host and port as the
    manifest URL."""
    got = _origin(url)
    if got is None:
        return False
    if test_mode:
        return got == _origin(manifest_url)
    return got == ("https", HOST, 443)


# ---- GitHub mirror addresses (2.0.0, B3) --------------------------------------------------------------------------------
def github_enabled() -> bool:
    """True once GITHUB_OWNER / GITHUB_REPO name a real repository (not the "OWNER" placeholder)."""
    return (GITHUB_OWNER != "OWNER" and bool(_GH_NAME_RE.fullmatch(GITHUB_OWNER or ""))
            and bool(_GH_NAME_RE.fullmatch(GITHUB_REPO or "")))


def github_api_url() -> str:
    return f"https://{GITHUB_API_HOST}/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"


def github_asset_url(version: str, tag: str | None = None) -> str:
    tag = tag or f"v{version}"
    return f"https://{GITHUB_HOST}/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/{tag}/Trigami-Setup-{version}.exe"


def _https_parts(url: str, limit: int = 8192):
    """(host, path) of a plain https URL on port 443 with no userinfo, or None. A longer limit than `_origin` because
    GitHub's signed asset links are long."""
    if not isinstance(url, str) or not url or len(url) > limit:
        return None
    if any(ord(c) < 33 or ord(c) == 127 or c == "\\" for c in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or "@" in parts.netloc or not parts.hostname or port not in (None, 443):
        return None
    return parts.hostname.lower(), parts.path


def _github_api_allowed(url: str) -> bool:
    """The release JSON: api.github.com only, the one repository (or GitHub's moved-repository form)."""
    got = _https_parts(url, 2048)
    if got is None or not github_enabled():
        return False
    host, path = got
    return host == GITHUB_API_HOST and (path == f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
                                        or bool(re.fullmatch(r"/repositories/[0-9]{1,12}/releases/latest", path)))


def _github_download_allowed(url: str) -> bool:
    """An installer download hop on GitHub: the repository's release download path on github.com, or GitHub's asset
    hosts it redirects to (signed, short-lived links). Never any other host."""
    got = _https_parts(url)
    if got is None or not github_enabled():
        return False
    host, path = got
    if host == GITHUB_HOST:
        return path.startswith(f"/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/")
    return host in GITHUB_ASSET_HOSTS


def download_hop_allowed(url: str, m: "Manifest", test_mode: bool, manifest_url: str) -> bool:
    """May the installer download go to (or be redirected to) `url`? A trigami.dev manifest: trigami.dev, or (production
    only) the GitHub mirror, because the site sends large files on to GitHub Releases. A GitHub manifest: GitHub only.
    The hash and the publisher signature are checked after the download either way."""
    if getattr(m, "source", SOURCE_SITE) == SOURCE_GITHUB:
        return _github_download_allowed(url)
    if allowed_origin(url, test_mode, manifest_url):
        return True
    return not test_mode and _github_download_allowed(url)


# ---- manifest ---------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Manifest:
    version: str
    build: int
    url: str
    sha256: str
    size: int
    notes: str = ""
    min_version: str | None = None
    date: str | None = None
    source: str = SOURCE_SITE  # 2.0.0: "site" (trigami.dev) or "github" (the GitHub Releases mirror)

    def to_dict(self) -> dict:
        d = {"version": self.version, "build": self.build, "url": self.url, "sha256": self.sha256, "size": self.size,
             "notes": self.notes, "min_version": self.min_version, "date": self.date}
        if self.source != SOURCE_SITE:
            d["source"] = self.source
        return d

    @classmethod
    def from_dict(cls, data, *, test_mode: bool | None = None, manifest_url: str | None = None) -> "Manifest":
        """Re-validates a saved dict (the state file). With no arguments the current address settings decide."""
        if test_mode is None or manifest_url is None:
            url, tm = globals()["manifest_url"]()
            test_mode, manifest_url = tm, url
        source = data.get("source", SOURCE_SITE) if isinstance(data, dict) else SOURCE_SITE
        if source not in (SOURCE_SITE, SOURCE_GITHUB):
            raise ManifestError("bad source")
        return _validate(data, test_mode=test_mode, manifest_url=manifest_url, source=source)


def _clean_notes(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out = [c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn")]
    return "".join(out).strip()[:NOTES_MAX]


def _version_text(value, what: str) -> str:
    if not isinstance(value, str) or not _VERSION_RE.fullmatch(value):
        raise ManifestError(f"bad {what}")
    return value


def _github_url_ok(url: str, version: str) -> bool:
    """A GitHub manifest's installer link: exactly the repository's release asset for this version (tag v<version> or
    <version>)."""
    return github_enabled() and url in (github_asset_url(version), github_asset_url(version, version))


def _validate(obj, *, test_mode: bool, manifest_url: str, source: str = SOURCE_SITE) -> Manifest:
    if not isinstance(obj, dict):
        raise ManifestError("not an object")
    version = _version_text(obj.get("version"), "version")
    build = obj.get("build")
    if isinstance(build, str) and re.fullmatch(r"[0-9]{1,6}", build):
        build = int(build)
    if isinstance(build, bool) or not isinstance(build, int) or not 1 <= build <= 999999:
        raise ManifestError("bad build")
    url = obj.get("url")
    # 2.0.0: trigami.dev's latest.json may also name the GitHub release asset itself (production only), since the site
    # host cannot hold the installer. Versions before 2.0.0 accept only the trigami.dev link (see docs/RELEASE_READINESS.md).
    if source == SOURCE_GITHUB or (not test_mode and isinstance(url, str) and _github_url_ok(url, version)):
        if not isinstance(url, str) or not _github_url_ok(url, version):
            raise ManifestError("bad url origin")
    else:
        if not isinstance(url, str) or not allowed_origin(url, test_mode, manifest_url):
            raise ManifestError("bad url origin")
        if "%" in url or "\\" in url or "?" in url or "#" in url:
            raise ManifestError("bad url characters")
        parts = urlsplit(url)
        path_match = _PATH_RE.fullmatch(parts.path)
        if parts.query or parts.fragment or not path_match or path_match.group(1) != version:
            raise ManifestError("bad url path")
    sha = obj.get("sha256")
    if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
        raise ManifestError("bad sha256")
    size = obj.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= INSTALLER_MAX:
        raise ManifestError("bad size")
    notes = obj.get("notes", "")
    if notes is None:
        notes = ""
    if not isinstance(notes, str):
        raise ManifestError("bad notes")
    min_version = obj.get("min_version")
    if min_version is not None:
        min_version = _version_text(min_version, "min_version")
    date = obj.get("date")
    if date is not None:
        if not isinstance(date, str) or not _DATE_RE.fullmatch(date):
            raise ManifestError("bad date")
        try:
            _dt.date.fromisoformat(date)
        except ValueError:
            raise ManifestError("bad date") from None
    return Manifest(version=version, build=build, url=url, sha256=sha.lower(), size=size, notes=_clean_notes(notes),
                    min_version=min_version, date=date, source=source)


def parse_manifest(data: bytes, *, test_mode: bool, manifest_url: str) -> Manifest:
    if not isinstance(data, (bytes, bytearray)) or len(data) > MANIFEST_MAX:
        raise ManifestError("too large")
    try:
        obj = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ManifestError("not valid JSON") from None
    return _validate(obj, test_mode=test_mode, manifest_url=manifest_url)


def parse_github_release(data: bytes) -> Manifest:
    """The Manifest from GitHub's `releases/latest` JSON. What the release must carry (docs/guide/updates.md):
    tag `v<version>` (or `<version>`); exactly one asset named `Trigami-Setup-<version>.exe`; its SHA-256 from GitHub's
    asset `digest` ("sha256:<hex>") or a `SHA256: <hex>` line in the release notes (both present must agree); a
    `Build: <n>` line in the notes; optionally `Minimum version: x.y.z`. Drafts and pre-releases are refused."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > GITHUB_MAX:
        raise ManifestError("too large")
    if not github_enabled():
        raise ManifestError("github mirror not configured")
    try:
        rel = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ManifestError("not valid JSON") from None
    if not isinstance(rel, dict):
        raise ManifestError("not an object")
    if rel.get("draft") not in (False, None) or rel.get("prerelease") not in (False, None):
        raise ManifestError("draft or pre-release")
    tag = rel.get("tag_name")
    m = _GH_TAG_RE.fullmatch(tag) if isinstance(tag, str) else None
    if not m:
        raise ManifestError("bad tag")
    version = m.group(1)
    body = rel.get("body") or ""
    if not isinstance(body, str):
        raise ManifestError("bad notes")
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    builds = _GH_BUILD_RE.findall(body)
    if len(builds) != 1:
        raise ManifestError("no build line")
    name = f"Trigami-Setup-{version}.exe"
    assets = rel.get("assets")
    if not isinstance(assets, list):
        raise ManifestError("no assets")
    found = [a for a in assets if isinstance(a, dict) and a.get("name") == name]
    if len(found) != 1:
        raise ManifestError("no installer asset")
    asset = found[0]
    if asset.get("state") not in (None, "uploaded"):
        raise ManifestError("asset not uploaded")
    sha = None
    digest = asset.get("digest")
    if isinstance(digest, str) and digest.lower().startswith("sha256:") and _SHA_RE.fullmatch(digest[7:]):
        sha = digest[7:].lower()
    body_shas = {x.lower() for x in _GH_SHA_RE.findall(body)}
    if len(body_shas) > 1 or (sha and body_shas and body_shas != {sha}):
        raise ManifestError("sha256 does not agree")
    sha = sha or (body_shas.pop() if body_shas else None)
    if not sha:
        raise ManifestError("bad sha256")
    mins = _GH_MIN_RE.findall(body)
    published = rel.get("published_at")
    date = published[:10] if isinstance(published, str) and _DATE_RE.fullmatch(published[:10]) else None
    notes = "\n".join(ln for ln in body.split("\n")
                      if not (_GH_BUILD_RE.fullmatch(ln) or _GH_SHA_RE.fullmatch(ln) or _GH_MIN_RE.fullmatch(ln)))
    obj = {"version": version, "build": builds[0], "url": asset.get("browser_download_url"), "sha256": sha,
           "size": asset.get("size"), "notes": notes, "min_version": mins[0] if len(mins) == 1 else None, "date": date}
    return _validate(obj, test_mode=False, manifest_url=PRODUCTION_URL, source=SOURCE_GITHUB)


# ---- network ----------------------------------------------------------------------------------------------------------
_ctx_lock = threading.Lock()
_ctx: ssl.SSLContext | None = None


def _ssl_context() -> ssl.SSLContext:
    """The certifi roots plus the Windows stores (a lab root trusted on this computer works for the lab test)."""
    global _ctx
    with _ctx_lock:
        if _ctx is None:
            try:
                import certifi
                ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:  # noqa: BLE001 - no certifi: the system roots alone
                ctx = ssl.create_default_context()
            try:
                ctx.load_default_certs()
            except Exception:  # noqa: BLE001
                pass
            _ctx = ctx
        return _ctx


class _Fail(Exception):
    """Internal: kind is 'unreachable' (network, TLS, timeout, 5xx, a refused redirect), 'missing' (4xx) or 'invalid'."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


@contextlib.contextmanager
def _get(url: str, *, accept: str, timeout: float, test_mode: bool, manifest_url: str, transport=None,
         allow: Callable[[str], bool] | None = None):
    """GET `url` (redirects followed by hand, only to an allowed origin, at most MAX_REDIRECTS) and yield the streamed
    response. No cookies, no proxy or environment settings, headers only User-Agent, Accept (and no encoding).
    `allow(url)` replaces the origin rule for redirects (the GitHub mirror)."""
    import httpx
    from . import __version__
    headers = {"User-Agent": f"Trigami/{__version__}", "Accept": accept, "Accept-Encoding": "identity"}
    kwargs = {"verify": _ssl_context(), "trust_env": False, "follow_redirects": False,
              "timeout": httpx.Timeout(timeout), "headers": headers}
    if transport is not None:
        kwargs["transport"] = transport
    client = httpx.Client(**kwargs)
    try:
        current = url
        for hop in range(MAX_REDIRECTS + 1):
            resp = client.send(client.build_request("GET", current), stream=True)
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                resp.close()
                if not location or hop >= MAX_REDIRECTS:
                    raise _Fail("unreachable")
                nxt = urljoin(current, location)
                ok = allow(nxt) if allow is not None else allowed_origin(nxt, test_mode, manifest_url)
                if not ok:
                    raise _Fail("unreachable")
                current = nxt
                continue
            try:
                if resp.status_code >= 500:
                    raise _Fail("unreachable")
                if resp.status_code != 200:
                    raise _Fail("missing")
                if (resp.headers.get("content-encoding") or "identity").lower() != "identity":
                    raise _Fail("invalid")
                yield resp
            finally:
                resp.close()
            return
    except _Fail:
        raise
    except (OSError, ssl.SSLError, httpx.HTTPError, ValueError):
        raise _Fail("unreachable") from None
    finally:
        client.close()


def fetch_detail(url: str, *, max_bytes: int = MANIFEST_MAX, timeout: float = CHECK_TIMEOUT, test_mode: bool = False,
                 manifest_url: str = PRODUCTION_URL, opener=None,
                 allow: Callable[[str], bool] | None = None) -> tuple[bytes | None, str]:
    """(bytes or None, outcome) with outcome 'ok', 'missing', 'invalid' or 'unreachable'. Never raises. `opener` is an
    optional httpx transport (tests). `allow(url)` replaces the origin rule for the address and its redirects."""
    if not (allow(url) if allow is not None else allowed_origin(url, test_mode, manifest_url)):
        return None, "unreachable"
    deadline = time.monotonic() + timeout
    try:
        with _get(url, accept="application/json", timeout=timeout, test_mode=test_mode, manifest_url=manifest_url,
                  transport=opener, allow=allow) as resp:
            declared = resp.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                return None, "invalid"
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_raw(8192):
                total += len(chunk)
                if total > max_bytes:
                    return None, "invalid"
                if time.monotonic() > deadline:
                    return None, "unreachable"
                chunks.append(chunk)
            return b"".join(chunks), "ok"
    except _Fail as exc:
        return None, exc.kind
    except Exception:  # noqa: BLE001 - never raises to the caller
        return None, "unreachable"


def fetch(url: str, *, max_bytes: int = MANIFEST_MAX, timeout: float = CHECK_TIMEOUT, test_mode: bool = False,
          manifest_url: str = PRODUCTION_URL, opener=None) -> bytes | None:
    """The body, or None on any failure (404, HTTP error, network, TLS, timeout, too large, a refused redirect)."""
    return fetch_detail(url, max_bytes=max_bytes, timeout=timeout, test_mode=test_mode, manifest_url=manifest_url,
                        opener=opener)[0]


# ---- state ------------------------------------------------------------------------------------------------------------
_state_lock = threading.RLock()


def _home(home) -> Path:
    return Path(home) if home is not None else config.config_home()


def load_state(home=None) -> dict:
    """The saved state, or {} when there is none or it does not parse."""
    path = _home(home) / STATE_FILE
    with _state_lock:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return data if isinstance(data, dict) else {}


def save_state(home, patch: dict) -> dict:
    """Merge `patch` into the state file (atomic write; unknown keys kept). A value of None removes the key."""
    from .ui.store import atomic_write_text
    path = _home(home) / STATE_FILE
    with _state_lock:
        state = load_state(home)
        for key, value in patch.items():
            if value is None:
                state.pop(key, None)
            else:
                state[key] = value
        atomic_write_text(path, json.dumps(state, indent=2, sort_keys=True) + "\n")
        return state


# ---- check ------------------------------------------------------------------------------------------------------------
def _iso(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fetch_github(url: str, *, max_bytes: int = GITHUB_MAX, timeout: float = CHECK_TIMEOUT, opener=None, **_kw):
    """The GitHub release JSON: api.github.com only (redirects too). Same (bytes|None, outcome) as `fetch_detail`."""
    return fetch_detail(url, max_bytes=max_bytes, timeout=timeout, test_mode=False, manifest_url=PRODUCTION_URL,
                        opener=opener, allow=_github_api_allowed)


def _ask_github(fn: Callable, timeout: float) -> tuple[Manifest | None, str]:
    """(manifest, reason) from the GitHub mirror; manifest None with a reason when it gave nothing usable."""
    url = github_api_url()
    try:
        got = fn(url, max_bytes=GITHUB_MAX, timeout=timeout, test_mode=False, manifest_url=url)
    except Exception:  # noqa: BLE001 - a check never raises
        got = (None, "unreachable")
    data, outcome = got if isinstance(got, tuple) else (got, "ok" if got is not None else "unreachable")
    if data is None:
        return None, f"github {outcome}"
    try:
        return parse_github_release(data), ""
    except ManifestError as exc:
        return None, f"github {exc.reason}"


def check(home=None, *, fetch_fn: Callable | None = None, now: Callable[[], float] = time.time,
          cur: tuple[str, str] | None = None, timeout: float = CHECK_TIMEOUT,
          github_fetch_fn: Callable | None = None) -> dict:
    """Ask trigami.dev once; when it cannot be reached or has no valid update information, ask the GitHub Releases mirror
    (2.0.0, B3; production address only, and only once GITHUB_OWNER is set). Returns {"result":
    current|available|none|unreachable, "at": iso, "manifest": Manifest|None, "reason": str, "source": "site"|"github"}
    and saves last_check_at, last_result and available in the state file.

    `fetch_fn(url, max_bytes=, timeout=, test_mode=, manifest_url=)` may return (bytes|None, outcome) like `fetch_detail`
    (the default), or plain bytes / None (None counts as unreachable). `github_fetch_fn` is the same for the mirror; when a
    test injects `fetch_fn` without it, the mirror is not asked (tests never reach the network)."""
    url, test_mode = manifest_url()
    cur_v, cur_b = cur or current_version()
    fn = fetch_fn or fetch_detail
    reason = ""
    manifest: Manifest | None = None
    try:
        got = fn(url, max_bytes=MANIFEST_MAX, timeout=timeout, test_mode=test_mode, manifest_url=url)
    except Exception:  # noqa: BLE001 - a check never raises
        got = (None, "unreachable")
    data, outcome = got if isinstance(got, tuple) else (got, "ok" if got is not None else "unreachable")
    if data is None:
        result = "unreachable" if outcome == "unreachable" else "none"
        reason = outcome
    else:
        try:
            manifest = parse_manifest(data, test_mode=test_mode, manifest_url=url)
            result = "available" if is_newer(manifest.version, manifest.build, cur_v, cur_b) else "current"
        except ManifestError as exc:
            result, reason = "none", exc.reason
    source = SOURCE_SITE
    gh_fn = github_fetch_fn or (fetch_github if fetch_fn is None else None)
    if result in ("unreachable", "none") and not test_mode and gh_fn is not None and github_enabled():
        gh_manifest, gh_reason = _ask_github(gh_fn, timeout)
        if gh_manifest is not None:
            reason = f"trigami.dev {reason or result}; used GitHub Releases"
            manifest, source = gh_manifest, SOURCE_GITHUB
            result = "available" if is_newer(manifest.version, manifest.build, cur_v, cur_b) else "current"
        else:
            reason = f"{reason or result}; {gh_reason}"
    if reason:
        log.info("update check: %s (%s)", result, reason)
    at = _iso(now())
    patch: dict = {"last_check_at": at, "last_result": result}
    if result == "available" and manifest is not None:
        patch["available"] = manifest.to_dict()
    elif result != "unreachable":  # an unreachable site keeps what the last good check found
        patch["available"] = None
    try:
        save_state(home, patch)
    except OSError as exc:
        log.info("update state not saved: %s", exc)
    return {"result": result, "at": at, "manifest": manifest if result == "available" else None, "reason": reason,
            "source": source}


# ---- download ---------------------------------------------------------------------------------------------------------
def _rmtree(path: Path) -> None:
    def onerror(func, p, _exc):
        try:
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=onerror)


def _under_updates(path: Path, home) -> bool:
    try:
        root = (_home(home) / UPDATES_DIR).resolve()
        target = Path(path).resolve()
        return target != root and root in target.parents
    except OSError:
        return False


def cleanup_updates(home, *, older_than: float | None = None, keep: Path | None = None, now: Callable[[], float] = time.time) -> None:
    """Remove folders under updates/ (all, or only those older than `older_than` seconds), except `keep`."""
    root = _home(home) / UPDATES_DIR
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    keep_resolved = None
    if keep is not None:
        with contextlib.suppress(OSError):
            keep_resolved = Path(keep).resolve()
    for entry in entries:
        try:
            if keep_resolved is not None and entry.resolve() == keep_resolved:
                continue
            if older_than is not None and now() - entry.stat().st_mtime < older_than:
                continue
            if entry.is_dir() and not entry.is_symlink():
                _rmtree(entry)
            else:
                entry.unlink()
        except OSError:
            continue


def _default_stream(url: str, *, test_mode: bool, manifest_url: str, read_timeout: float, expected: int, transport=None,
                    allow: Callable[[str], bool] | None = None) -> Iterator[bytes]:
    """Yield the installer body in chunks. Raises UpdateError with a plain reason."""
    try:
        with _get(url, accept="application/octet-stream", timeout=read_timeout, test_mode=test_mode,
                  manifest_url=manifest_url, transport=transport, allow=allow) as resp:
            declared = resp.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > expected:
                raise UpdateError(R_TOO_BIG)
            try:
                yield from resp.iter_raw(64 * 1024)
            except UpdateError:
                raise
            except Exception:  # noqa: BLE001 - the body stopped partway
                raise UpdateError(R_UNFINISHED) from None
    except _Fail as exc:
        raise UpdateError(R_BAD_INFO if exc.kind == "invalid" else R_UNREACHABLE) from None


def download(m: Manifest, home, *, progress: Callable[[int, int], None] | None = None, cancel: threading.Event | None = None,
             fetch_stream: Callable | None = None, test_mode: bool = False, manifest_url: str = PRODUCTION_URL,
             read_timeout: float = READ_TIMEOUT, deadline: float = DOWNLOAD_DEADLINE, transport=None) -> Path:
    """Download the installer into a fresh private folder `<home>/updates/<random>` and return the file path. The file name
    is built from the validated version, never from the URL. On any failure or cancel the folder is deleted and
    UpdateError is raised. `fetch_stream(url, test_mode=, manifest_url=, read_timeout=, expected=)` yields byte chunks."""
    home = _home(home)
    if getattr(m, "source", SOURCE_SITE) == SOURCE_GITHUB:
        if not _github_url_ok(m.url, m.version):
            raise UpdateError(R_BAD_INFO)
    elif not (allowed_origin(m.url, test_mode, manifest_url)
              or (not test_mode and _github_url_ok(m.url, m.version))):
        raise UpdateError(R_BAD_INFO)
    root = home / UPDATES_DIR
    from .ui.store import ensure_private_dir
    ensure_private_dir(root)
    keep = None
    pending = load_state(home).get("pending")
    if isinstance(pending, dict) and isinstance(pending.get("dir"), str):
        try:
            if time.time() - float(pending.get("started_at_epoch") or 0) < PENDING_FRESH_SECONDS:
                keep = Path(pending["dir"])
        except (TypeError, ValueError):
            keep = None
    cleanup_updates(home, keep=keep)
    folder = Path(tempfile.mkdtemp(prefix="u-", dir=str(root)))
    target = folder / f"Trigami-Setup-{m.version}.exe"
    def hop_ok(u: str) -> bool:
        return download_hop_allowed(u, m, test_mode, manifest_url)

    stream_fn = fetch_stream or (lambda url, **kw: _default_stream(url, transport=transport, allow=hop_ok, **kw))
    try:
        t0 = time.monotonic()
        done = 0
        digest = hashlib.sha256()
        with open(target, "wb") as out:
            stream = stream_fn(m.url, test_mode=test_mode, manifest_url=manifest_url, read_timeout=read_timeout, expected=m.size)
            try:
                for chunk in stream:
                    if cancel is not None and cancel.is_set():
                        raise UpdateError(R_CANCELED, canceled=True)
                    if time.monotonic() - t0 > deadline:
                        raise UpdateError(R_UNFINISHED)
                    done += len(chunk)
                    if done > m.size:
                        raise UpdateError(R_TOO_BIG)
                    out.write(chunk)
                    digest.update(chunk)
                    if progress is not None:
                        progress(done, m.size)
            finally:
                close = getattr(stream, "close", None)
                if close:
                    with contextlib.suppress(Exception):
                        close()
        if cancel is not None and cancel.is_set():
            raise UpdateError(R_CANCELED, canceled=True)
        if done != m.size:
            raise UpdateError(R_UNFINISHED)
        if digest.hexdigest() != m.sha256:  # a quick first check; verify() does the one that counts
            raise UpdateError(R_CHECKSUM)
        return target
    except BaseException as exc:
        _rmtree(folder)
        if isinstance(exc, UpdateError):
            raise
        if isinstance(exc, Exception):
            raise UpdateError(R_UNFINISHED) from None
        raise


# ---- verify and hold ---------------------------------------------------------------------------------------------------
def powershell_path() -> str:
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    return str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000

_SIG_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
  # build 83 security review: only Windows' own modules (a planted module in the user's module folder cannot answer)
  $env:PSModulePath = Join-Path $PSHOME 'Modules'
  Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security') -ErrorAction Stop
  Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Management') -ErrorAction Stop
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  $p = $env:TRIGAMI_UPDATE_FILE
  $s = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $p
  $c = $s.SignerCertificate
  $o = [ordered]@{ status = [string]$s.Status; signer_cn = $null; issuer_cn = $null; ekus = @(); file_version = $null; product_name = $null; file_description = $null }
  if ($c) {
    $o.signer_cn = $c.GetNameInfo('SimpleName', $false)
    $o.issuer_cn = $c.GetNameInfo('SimpleName', $true)
    $e = @()
    foreach ($x in $c.Extensions) { if ($x.Oid.Value -eq '2.5.29.37') { foreach ($u in $x.EnhancedKeyUsages) { $e += [string]$u.Value } } }
    $o.ekus = $e
  }
  $v = (Microsoft.PowerShell.Management\Get-Item -LiteralPath $p).VersionInfo
  $o.file_version = $v.FileVersion
  $o.product_name = $v.ProductName
  $o.file_description = $v.FileDescription
  $o | ConvertTo-Json -Compress
} catch { '{"status":"Error"}' }
"""


def _ps_env() -> dict:
    """The environment for the PowerShell children: this one, with PSModulePath set to Windows' own module folder only
    (build 83 security review)."""
    env = dict(os.environ)
    root = env.get("SystemRoot") or env.get("windir") or r"C:\Windows"
    env["PSModulePath"] = str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "Modules")
    return env


def authenticode_check(path, *, run=subprocess.run, timeout: float = 60) -> dict:
    """Ask Windows PowerShell about a file's signature. Returns {status, signer_cn, issuer_cn, ekus, file_version,
    product_name}; any error is {"status": "Error"}. The path goes only through an environment variable."""
    err = {"status": "Error", "signer_cn": None, "issuer_cn": None, "ekus": [], "file_version": None, "product_name": None,
           "file_description": None}
    try:
        env = _ps_env()
        env["TRIGAMI_UPDATE_FILE"] = str(path)
        cmd = [powershell_path(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _SIG_SCRIPT]
        done = run(cmd, env=env, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                   creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0)
        text = (done.stdout or b"").decode("utf-8", "replace") if isinstance(done.stdout, (bytes, bytearray)) else str(done.stdout or "")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        data = json.loads(lines[-1]) if lines else None
        if not isinstance(data, dict):
            return err
        ekus = data.get("ekus") or []
        if isinstance(ekus, str):
            ekus = [ekus]
        out = {"status": str(data.get("status") or "Error"),
               "signer_cn": data.get("signer_cn") if isinstance(data.get("signer_cn"), str) else None,
               "issuer_cn": data.get("issuer_cn") if isinstance(data.get("issuer_cn"), str) else None,
               "ekus": [str(x) for x in ekus] if isinstance(ekus, list) else [],
               "file_version": data.get("file_version").strip() if isinstance(data.get("file_version"), str) else None,
               "product_name": data.get("product_name").strip() if isinstance(data.get("product_name"), str) else None,
               "file_description": data.get("file_description").strip() if isinstance(data.get("file_description"), str) else None}
        return out
    except Exception:  # noqa: BLE001 - any error means "could not check", which fails the update
        return err


class LockedInstaller:
    """The installer file held open for reading with sharing set to FILE_SHARE_READ only: while this object is open
    nobody can write to, rename or delete the file. Closed only by close() or by the process exiting."""

    def __init__(self, path: Path, fh, sha256: str, file_version: str | None = None):
        self.path = Path(path)
        self.folder = self.path.parent
        self._fh = fh
        self.sha256 = sha256
        self.file_version = file_version

    @property
    def closed(self) -> bool:
        return self._fh is None

    def close(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            with contextlib.suppress(Exception):
                fh.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _open_locked(path: Path):
    """Open `path` with CreateFileW(GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING) and return a binary file object over the
    handle. Raises OSError when it cannot be opened (or off Windows)."""
    if sys.platform != "win32":
        raise OSError("the deny-write lock needs Windows")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(Path(path).resolve()), 0x80000000, 0x00000001, None, 3, 0x80, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        kernel32.CloseHandle(handle)
        raise
    return os.fdopen(fd, "rb")


def _discard_folder(path: Path) -> None:
    folder = Path(path).parent
    # Only a folder directly inside the updates folder is ever removed.
    if folder.parent.name == UPDATES_DIR and folder.name:
        with contextlib.suppress(Exception):
            _rmtree(folder)


def verify(path, m: Manifest, cur: tuple[str, str] | None = None, *, sigcheck: Callable = authenticode_check,
           open_locked: Callable = _open_locked) -> LockedInstaller:
    """Hold the file, hash all of it through the held handle, then check the signature and version. Returns the
    LockedInstaller (keep it open until the app exits). On any failure: closes the handle, deletes the folder and raises
    UpdateError with one of the plain reasons."""
    path = Path(path)
    cur_v, cur_b = cur or current_version()
    fh = None
    try:
        try:
            fh = open_locked(path)
        except OSError:
            raise UpdateError(R_UNFINISHED) from None
        digest = hashlib.sha256()
        total = 0
        fh.seek(0)
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            total += len(block)
            if total > INSTALLER_MAX:
                raise UpdateError(R_TOO_BIG)
            digest.update(block)
        if total != m.size:
            raise UpdateError(R_TOO_BIG if total > m.size else R_UNFINISHED)
        if digest.hexdigest() != m.sha256:
            raise UpdateError(R_CHECKSUM)
        try:
            sig = sigcheck(path)
        except Exception:  # noqa: BLE001
            sig = {"status": "Error"}
        if not isinstance(sig, dict):
            sig = {"status": "Error"}
        status = str(sig.get("status") or "Error")
        if status == "NotSigned":
            raise UpdateError(R_NOT_SIGNED)
        if status != "Valid":
            raise UpdateError(R_BAD_SIGNATURE)
        ekus = sig.get("ekus") or []
        ekus = [str(x) for x in ekus] if isinstance(ekus, list) else []
        issuer = sig.get("issuer_cn")
        if (sig.get("signer_cn") != PUBLISHER
                or not any(e in ekus for e in IDENTITY_EKUS) or CODE_SIGNING_EKU not in ekus
                or not isinstance(issuer, str) or not issuer.startswith(ISSUER_PREFIX)):
            raise UpdateError(R_NOT_SIGNED)
        if (str(sig.get("product_name") or "").strip() != PRODUCT_NAME
                or str(sig.get("file_description") or "").strip() != INSTALLER_DESCRIPTION):
            raise UpdateError(R_NOT_INSTALLER)
        if sig.get("file_version") != f"{m.version}.{m.build}" or not is_newer(m.version, m.build, cur_v, cur_b):
            raise UpdateError(R_NOT_NEWER)
        return LockedInstaller(path, fh, digest.hexdigest(), sig.get("file_version"))
    except BaseException:
        if fh is not None:
            with contextlib.suppress(Exception):
                fh.close()
        _discard_folder(path)
        raise


# ---- registry ---------------------------------------------------------------------------------------------------------
class Registration(tuple):
    """(path, hive): the install folder the Inno uninstall key records and where ("HKCU" or "HKLM"). When there is no
    registration it is (None, None) and falsy."""

    def __new__(cls, path: Path | None, hive: str | None):
        return super().__new__(cls, (path, hive))

    def __bool__(self) -> bool:
        return self[0] is not None


def registered_install_dir(*, winreg_mod=None) -> Registration:
    """InstallLocation from the `{AppId}_is1` uninstall key, HKCU first, then HKLM."""
    wr = winreg_mod
    if wr is None:
        try:
            import winreg as wr  # type: ignore[no-redef]
        except ImportError:
            return Registration(None, None)
    key_path = UNINSTALL_KEY
    attempts = [("HKCU", wr.HKEY_CURRENT_USER, 0), ("HKLM", wr.HKEY_LOCAL_MACHINE, 0),
                ("HKLM", wr.HKEY_LOCAL_MACHINE, getattr(wr, "KEY_WOW64_32KEY", 0))]
    for hive, root, extra in attempts:
        try:
            with wr.OpenKey(root, key_path, 0, wr.KEY_READ | extra) as key:
                value, _kind = wr.QueryValueEx(key, "InstallLocation")
        except OSError:
            continue
        if isinstance(value, str) and value.strip():
            return Registration(Path(value.strip().rstrip("\\/") or value.strip()), hive)
    return Registration(None, None)


# ---- launch -----------------------------------------------------------------------------------------------------------
# The helper runs in its own process after this app has exited. Inputs come ONLY through TRIGAMI_UPD_* environment
# variables; nothing user-controlled is in the command line. It never contains a double quote (it builds them with [char]34),
# so no command-line quoting can change what it means.
HELPER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$q = [char]34
$dir = $env:TRIGAMI_UPD_DIR
$file = $env:TRIGAMI_UPD_FILE
$exe = $env:TRIGAMI_UPD_EXE
$mode = $env:TRIGAMI_UPD_MODE
$stream = $null
$code = $null
$err = $null
$appGone = $false
try {
  # build 83 security review: only Windows' own modules (a planted module in the user's module folder cannot answer)
  $env:PSModulePath = Join-Path $PSHOME 'Modules'
  $appPid = [int]$env:TRIGAMI_UPD_APP_PID
  $proc = Microsoft.PowerShell.Management\Get-Process -Id $appPid -ErrorAction SilentlyContinue
  if ($proc) {
    [void]$proc.WaitForExit(120000)
    if (-not $proc.HasExited) { throw 'Trigami did not close in time' }
  }
  $appGone = $true
  Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security') -ErrorAction Stop
  Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Management') -ErrorAction Stop
  $until = (Get-Date).AddSeconds(20)
  while ((Get-Date) -lt $until) {
    $left = @(Microsoft.PowerShell.Management\Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })
    if ($left.Count -eq 0) { break }
    Start-Sleep -Milliseconds 500
  }
  $stream = [System.IO.File]::Open($file, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $hash = ([System.BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-', '').ToLowerInvariant()
  if ($hash -ne $env:TRIGAMI_UPD_SHA256.ToLowerInvariant()) { throw 'the download did not match its checksum' }
  $sig = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $file
  if ([string]$sig.Status -ne 'Valid') { throw 'the signature is not valid' }
  $cert = $sig.SignerCertificate
  $ekus = @()
  foreach ($x in $cert.Extensions) { if ($x.Oid.Value -eq '2.5.29.37') { foreach ($u in $x.EnhancedKeyUsages) { $ekus += [string]$u.Value } } }
  $identity = @($env:TRIGAMI_UPD_EKUS.Split(';') | Where-Object { $ekus -contains $_ })
  if ($cert.GetNameInfo('SimpleName', $false) -ne $env:TRIGAMI_UPD_PUBLISHER) { throw 'the file is not signed by G3NO SYSTEMS, LLC' }
  if (-not $cert.GetNameInfo('SimpleName', $true).StartsWith($env:TRIGAMI_UPD_ISSUER_PREFIX)) { throw 'the file is not signed by G3NO SYSTEMS, LLC' }
  if ($identity.Count -eq 0 -or ($ekus -notcontains '1.3.6.1.5.5.7.3.3')) { throw 'the file is not signed by G3NO SYSTEMS, LLC' }
  $vi = (Microsoft.PowerShell.Management\Get-Item -LiteralPath $file).VersionInfo
  if (([string]$vi.ProductName).Trim() -ne 'Trigami' -or ([string]$vi.FileDescription).Trim() -ne 'Trigami Setup') { throw 'the file is not a Trigami installer' }
  if (([string]$vi.FileVersion).Trim() -ne $env:TRIGAMI_UPD_FILEVERSION) { throw 'the installer is not a newer version' }
  $log = '/LOG=' + $q + $dir + '\installer.log' + $q
  $inst = Microsoft.PowerShell.Management\Start-Process -FilePath $file -ArgumentList @('/SILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CLOSEAPPLICATIONS', '/SP-', $log) -PassThru
  $null = $inst.Handle
  if ($inst.WaitForExit(1800000)) { $code = $inst.ExitCode } else { throw 'the installer did not finish in time' }
} catch {
  $err = [string]$_.Exception.Message
}
if ($stream) { try { $stream.Close() } catch {} }
try {
  $o = [ordered]@{ code = $code; error = $err; finished_at = (Get-Date).ToString('o') }
  [System.IO.File]::WriteAllText((Join-Path $dir 'result.json'), ($o | ConvertTo-Json -Compress))
} catch {}
if ($appGone) {
  try {
    if ($mode -eq 'supervised') {
      if ($env:TRIGAMI_UPD_PAUSE) { Remove-Item -LiteralPath $env:TRIGAMI_UPD_PAUSE -Force -ErrorAction SilentlyContinue }
    } else {
      $conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
      Microsoft.PowerShell.Management\Start-Process -FilePath $conhost -ArgumentList @('--headless', ($q + $exe + $q), 'gui')
    }
  } catch {}
}
"""


def launch(locked: LockedInstaller, m: Manifest, *, mode: str, home, exe: str, pause_file=None,
           popen: Callable = subprocess.Popen, getpid: Callable[[], int] = os.getpid,
           cur: tuple[str, str] | None = None) -> None:
    """Record `pending`, then start ONLY the helper PowerShell (it runs the installer after this app is gone). The caller
    quits the app afterward. `mode` is 'desktop' or 'supervised'. Raises UpdateError(R_NOT_STARTED) when the helper cannot
    start (and clears `pending`). It decides nothing about being busy or who asked: the API layer does."""
    if mode not in ("desktop", "supervised"):
        raise UpdateError(R_NOT_STARTED)
    home = _home(home)
    cur_v, cur_b = cur or current_version()
    now = time.time()
    save_state(home, {"pending": {"from_version": cur_v, "from_build": str(cur_b), "to_version": m.version,
                                  "to_build": str(m.build), "started_at": _iso(now), "started_at_epoch": now,
                                  "dir": str(locked.folder)}})
    # Build 83 review: the onefile bootstrap's own variables must not reach the relaunched trigami.exe through the helper.
    env = {k: v for k, v in _ps_env().items() if not k.upper().startswith("NUITKA_")}
    env.update({
        "TRIGAMI_UPD_FILE": str(locked.path),
        "TRIGAMI_UPD_SHA256": m.sha256,
        "TRIGAMI_UPD_FILEVERSION": f"{m.version}.{m.build}",
        "TRIGAMI_UPD_PUBLISHER": PUBLISHER,
        "TRIGAMI_UPD_EKUS": ";".join(IDENTITY_EKUS),
        "TRIGAMI_UPD_ISSUER_PREFIX": ISSUER_PREFIX,
        "TRIGAMI_UPD_APP_PID": str(getpid()),
        "TRIGAMI_UPD_EXE": str(exe),
        "TRIGAMI_UPD_DIR": str(locked.folder),
        "TRIGAMI_UPD_MODE": mode,
    })
    if mode == "supervised" and pause_file:
        env["TRIGAMI_UPD_PAUSE"] = str(pause_file)
    else:
        env.pop("TRIGAMI_UPD_PAUSE", None)
    cmd = [powershell_path(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
           "-Command", HELPER_SCRIPT]
    base = _CREATE_NO_WINDOW
    flags = base | _CREATE_NEW_PROCESS_GROUP | _CREATE_BREAKAWAY_FROM_JOB if mode == "desktop" else base
    devnull = subprocess.DEVNULL
    try:
        try:
            popen(cmd, env=env, creationflags=flags, close_fds=True, stdin=devnull, stdout=devnull, stderr=devnull)
        except OSError as exc:
            # Windows refuses breakaway (ERROR_ACCESS_DENIED) when the job forbids it: start without it.
            if mode == "desktop":
                popen(cmd, env=env, creationflags=base | _CREATE_NEW_PROCESS_GROUP, close_fds=True,
                      stdin=devnull, stdout=devnull, stderr=devnull)
            else:
                raise
    except Exception:  # noqa: BLE001
        with contextlib.suppress(Exception):
            save_state(home, {"pending": None})
        raise UpdateError(R_NOT_STARTED) from None


# ---- after the restart --------------------------------------------------------------------------------------------------
def finish_pending(home, cur: tuple[str, str] | None = None, *, now: Callable[[], float] = time.time) -> dict | None:
    """Call once at app start. If an update was started, read its result file and record `last_install` (ok when this
    running version is the one that was installed), clear `pending` and remove the folder. Old folders under updates/
    (over a day) are removed. Returns the new `last_install` dict, or None when nothing was pending (or it may still run)."""
    home = _home(home)
    cur_v, cur_b = cur or current_version()
    state = load_state(home)
    pending = state.get("pending")
    if not isinstance(pending, dict):
        cleanup_updates(home, older_than=86400, now=now)
        return None
    folder = Path(str(pending.get("dir") or ""))
    to_v, to_b = str(pending.get("to_version") or ""), str(pending.get("to_build") or "")
    ok = (cur_v, str(cur_b)) == (to_v, to_b)
    result: dict = {}
    if folder.name and _under_updates(folder, home):
        with contextlib.suppress(OSError, ValueError):
            data = json.loads((folder / "result.json").read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                result = data
    started = pending.get("started_at_epoch")
    if not result and not ok and isinstance(started, (int, float)) and now() - started < INSTALL_WAIT_SECONDS:
        return None  # the helper may still be running the installer
    code = result.get("code") if isinstance(result.get("code"), int) and not isinstance(result.get("code"), bool) else None
    error = result.get("error") if isinstance(result.get("error"), str) else None
    last = {"from": str(pending.get("from_version") or ""), "from_build": str(pending.get("from_build") or ""),
            "to": to_v, "to_build": to_b, "ok": bool(ok), "code": code, "error": error, "at": _iso(now())}
    with contextlib.suppress(OSError):
        save_state(home, {"pending": None, "last_install": last})
    if folder.name and _under_updates(folder, home):
        _rmtree(folder)
    cleanup_updates(home, older_than=86400, now=now)
    return last
