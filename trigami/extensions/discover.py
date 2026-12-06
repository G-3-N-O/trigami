"""Find installed extensions without running any of their code (ARCHITECTURE 1.9).

Three places, in this order, and the first to use a name wins:

1. built in: the examples that ship inside Trigami (`trigami/extensions/builtin`)
2. packages: Python packages with an entry point in the group `trigami.extensions`
3. folders: `<config home>/extensions/<name>/trigami-extension.toml`

Only the manifest is read here. Importing an extension happens later, in `host.py`, and only for an
extension the user enabled for the project and whose digest still matches. Nothing is fetched from the
internet, ever.
"""

from __future__ import annotations

import hashlib
import importlib.metadata as md
import importlib.resources as res
from dataclasses import dataclass
from pathlib import Path

from .manifest import MANIFEST_NAME, Manifest, ManifestError, parse_manifest
from .signing import SIG_NAME, claims_official, verify_signature

EP_GROUP = "trigami.extensions"
MAX_FILES = 300
MAX_BYTES = 5_000_000
_SKIP_DIRS = {"__pycache__", ".git", ".venv", "node_modules"}


@dataclass(frozen=True)
class Found:
    name: str  # the manifest name, or the folder or entry-point name when the manifest is unusable
    source: str  # builtin | package | folder
    manifest: Manifest | None
    error: str = ""
    digest: str = ""
    path: Path | None = None  # folder extensions
    module: str = ""  # package and builtin extensions: the module to import
    attr: str = "register"
    where: str = ""  # shown to the user
    signed: bool = False  # the official signature checked out (folder extensions); built-ins ship inside the signed program

    @property
    def ok(self) -> bool:
        return self.manifest is not None and not self.error


def is_link(p: Path) -> bool:
    """A symlink, a junction or any other reparse point. Extensions may contain none: a link could point a copy or a
    write at a file outside the extension."""
    try:
        if p.is_symlink():
            return True
    except OSError:
        return True
    from .. import sandbox
    return sandbox.is_reparse_point(p)


def digest_of(parts: list[tuple[str, bytes]]) -> str:
    h = hashlib.sha256()
    for rel, data in sorted(parts, key=lambda p: p[0]):
        h.update(rel.encode("utf-8", "replace") + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()


def _folder_parts(root: Path, skip_root: tuple = ("trigami-extension.sig",)) -> list[tuple[str, bytes]]:
    """Every file under an extension folder, relative name and content. Bounded; a folder past the
    bounds gets a digest that mentions the overflow, so it can still be listed but never matches."""
    out: list[tuple[str, bytes]] = []
    total = 0
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            entries = sorted(cur.iterdir())
        except OSError:
            continue
        for p in entries:
            if is_link(p):
                out.append((p.relative_to(root).as_posix() + "@link", str(p).encode()))
                continue
            if p.is_dir():
                if p.name not in _SKIP_DIRS:
                    stack.append(p)
                continue
            if cur == root and p.name in skip_root:
                continue  # the signature is over everything else (a staged copy also leaves out its own marker)
            try:
                data = p.read_bytes()
            except OSError:
                data = b"<unreadable>"
            total += len(data)
            out.append((p.relative_to(root).as_posix(), data))
            if len(out) > MAX_FILES or total > MAX_BYTES:
                out.append(("<too-large>", b"1"))
                return out
    return out


def _read_manifest_text(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _bad(name: str, source: str, where: str, exc: object, **kw) -> Found:
    return Found(name=name, source=source, manifest=None, error=str(exc), where=where, **kw)


def discover_folders(home: Path) -> list[Found]:
    base = Path(home) / "extensions"
    if not base.is_dir():
        return []
    out: list[Found] = []
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        if is_link(d):
            out.append(_bad(d.name, "folder", str(d), "it is a link (a junction or symbolic link), which is not allowed", path=d))
            continue
        mf = d / MANIFEST_NAME
        if not mf.is_file():
            out.append(_bad(d.name, "folder", str(d), f"no {MANIFEST_NAME} in this folder", path=d))
            continue
        try:
            text = _read_manifest_text(mf)
            m = parse_manifest(text, source=f"{d.name}/{MANIFEST_NAME}")
            if m.has_code:
                entry = d / (m.entry or "main.py")
                if not entry.is_file():
                    raise ManifestError(f"the code file {m.entry or 'main.py'} is missing")
            parts = _folder_parts(d)
            links = [r for r, _ in parts if r.endswith("@link")]
            if links:
                raise ManifestError(f"it contains a link or junction ({links[0][:-5]}), which is not allowed")
            digest = digest_of(parts)
            signed = False
            sig_file = d / SIG_NAME
            if sig_file.is_file():
                try:
                    signed = verify_signature(digest, sig_file.read_text(encoding="utf-8")[:4096])
                except OSError:
                    signed = False
            if claims_official(m, "folder") and not signed:
                raise ManifestError(
                    "it presents itself as an official Trigami extension, but its signature is missing or does not match "
                    "its files, so it was not loaded")
            out.append(Found(m.name, "folder", m, digest=digest, path=d, where=str(d), signed=signed))
        except (ManifestError, OSError, UnicodeDecodeError) as exc:
            out.append(_bad(d.name, "folder", str(d), exc, path=d))
    return out


def discover_packages() -> list[Found]:
    out: list[Found] = []
    try:
        eps = list(md.entry_points(group=EP_GROUP))
    except Exception:
        return out
    for ep in eps:
        module, _sep, attr = ep.value.partition(":")
        module, attr = module.strip(), (attr.strip() or "register")
        top = module.split(".", 1)[0]
        dist = getattr(ep, "dist", None)
        where = f"package {getattr(dist, 'name', '?')} {getattr(dist, 'version', '')}".strip()
        try:
            if dist is None:
                raise ManifestError("the package's files could not be found")
            files = [f for f in (dist.files or []) if f.parts and f.parts[0] == top]
            mf = next((f for f in files if f.name == MANIFEST_NAME), None)
            if mf is None:
                raise ManifestError(f"the package has no {MANIFEST_NAME} inside '{top}'")
            text = _read_manifest_text(Path(dist.locate_file(mf)))
            m = parse_manifest(text, source=f"{ep.name}/{MANIFEST_NAME}")
            if claims_official(m, "package"):  # a package carries no signature file: it can never be official
                raise ManifestError("it presents itself as an official Trigami extension, but packages cannot be signed, "
                                    "so it was not loaded")
            parts = [(f"{dist.name}=={dist.version}", b"")]
            total = 0
            for f in files:
                if f.suffix in (".py", ".toml", ".json") and len(parts) < MAX_FILES:
                    data = Path(dist.locate_file(f)).read_bytes()
                    total += len(data)
                    parts.append((f.as_posix(), data))
                    if total > MAX_BYTES:
                        parts.append(("<too-large>", b"1"))
                        break
            out.append(Found(m.name, "package", m, digest=digest_of(parts), module=module, attr=attr, where=where))
        except (ManifestError, OSError, UnicodeDecodeError) as exc:
            out.append(_bad(ep.name, "package", where, exc, module=module, attr=attr))
    return out


def discover_builtin() -> list[Found]:
    out: list[Found] = []
    try:
        root = res.files("trigami.extensions.builtin")
        dirs = sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))),
                      key=lambda p: p.name)
    except Exception:
        return out
    for d in dirs:
        try:
            mf = d / MANIFEST_NAME
            if not mf.is_file():
                continue
            text = mf.read_text(encoding="utf-8")
            m = parse_manifest(text, source=f"{d.name}/{MANIFEST_NAME}")
            parts = [(p.name, p.read_bytes()) for p in d.iterdir() if p.is_file() and p.suffix in (".py", ".toml")]
            module = f"trigami.extensions.builtin.{d.name}" if m.has_code else ""
            out.append(Found(m.name, "builtin", m, digest=digest_of(parts), module=module, where="comes with Trigami", signed=True))
        except (ManifestError, OSError, UnicodeDecodeError) as exc:
            out.append(_bad(d.name, "builtin", "comes with Trigami", exc))
    return out


def discover(home: Path) -> list[Found]:
    """Everything installed. A repeated name is kept only once (the first source wins) and the later one
    is listed with an error saying so, so a folder can never shadow a built-in or a package."""
    seen: dict[str, Found] = {}
    out: list[Found] = []
    for f in [*discover_builtin(), *discover_packages(), *discover_folders(home)]:
        if f.ok and f.name in seen:
            f = Found(f.name, f.source, None, f"another extension called '{f.name}' is already installed "
                      f"({seen[f.name].where})", where=f.where, path=f.path, module=f.module)
        elif f.ok:
            seen[f.name] = f
        out.append(f)
    return out
