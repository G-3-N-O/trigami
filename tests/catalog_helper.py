"""A tiny pack builder for the catalog tests (build 69, item 10). The app never holds a private key; only tests and publishers do."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

from trigami import catalog

SKILL_BODY = "When to use: the log folder grows large.\n\nSteps\n1. Open the log folder.\n2. Move the old files into an archive folder.\n\nHow to check: the folder is smaller.\n"


def skill_md(name: str, desc: str = "Rotate the log folder") -> str:
    return f'---\nname: {name}\ndescription: "{desc}"\n---\n\n{SKILL_BODY}'


def lessons_json(lessons=None) -> str:
    lessons = lessons if lessons is not None else [
        {"problem": "pip install fails with a certificate error on the office network", "fix": "Run pip with the --trusted-host option for the package index, then retry the install.", "tags": "pip"},
        {"problem": "the push is rejected because the remote branch has new commits", "fix": "Bring in the remote changes first, then push again.", "tags": "git"}]
    return json.dumps({"format": "trigami-wisdom-pack", "version": 1, "lessons": lessons})


def new_key():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    priv = Ed25519PrivateKey.generate()
    raw = priv.public_key().public_bytes_raw()
    return priv, catalog.b64u_encode(raw)


def build(skills: dict | None = None, lessons: str | None = "default", *, pack_id="demo-pack", publisher="Demo Publisher", key=None,
          extra: dict | None = None, name="Demo pack", version="1.0.0") -> dict[str, bytes]:
    """The files of a pack as {relative path: bytes}. `skills` maps a skill name to {relative file: text}; None as the value gets a
    SKILL.md. `key` is (private key, public key text) to sign with (None: unsigned). `extra` adds unlisted files (to test that they are refused)."""
    skills = {"rotate-logs": None} if skills is None else skills
    files: dict[str, bytes] = {}
    items = []
    for sname, sfiles in skills.items():
        sfiles = sfiles or {"SKILL.md": skill_md(sname)}
        listed = []
        for rel, text in sfiles.items():
            data = text if isinstance(text, bytes) else text.encode("utf-8")
            path = f"skills/{sname}/{rel}"
            files[path] = data
            listed.append({"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        items.append({"kind": "skill", "name": sname, "files": listed})
    if lessons:
        text = lessons_json() if lessons == "default" else lessons
        data = text.encode("utf-8")
        files["lessons/lessons.json"] = data
        items.append({"kind": "lessons", "name": "lessons", "files": [{"path": "lessons/lessons.json", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}]})
    manifest = {"format": catalog.FORMAT, "version": 1, "pack_id": pack_id, "name": name, "pack_version": version,
                "publisher": {"name": publisher}, "created": "2026-11-15", "description": "A pack for tests.", "items": items}
    raw = catalog.canonical_manifest(manifest)
    files[catalog.MANIFEST] = raw
    if key is not None:
        priv, pub_b64 = key
        files[catalog.SIGNATURE] = json.dumps({"key": pub_b64, "sig": catalog.b64u_encode(priv.sign(catalog.DOMAIN + raw))}).encode()
    for rel, data in (extra or {}).items():
        files[rel] = data if isinstance(data, bytes) else data.encode("utf-8")
    return files


def write_zip(files: dict[str, bytes], path: Path | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in files.items():
            zf.writestr(rel, data)
    raw = buf.getvalue()
    if path is not None:
        Path(path).write_bytes(raw)
    return raw


def write_folder(files: dict[str, bytes], root: Path) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root
