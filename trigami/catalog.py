"""Skill and lesson packs: browse, check and install a signed pack from a file or folder on this computer (build 69, 1.13.0, item 10).

No server and no network: a pack is a zip file or a folder the user points at. Nothing in a pack is ever run.

Pack layout (a zip file or a folder, nothing else is allowed in it):
    manifest.json            the manifest (JSON text, at most 64 KB); the signature covers its exact bytes
    manifest.sig             optional: {"key": <32 byte Ed25519 public key, base64url>, "sig": <base64url>}
    skills/<name>/...        a skill folder in the SKILL.md format (SKILL.md plus references/, templates/, scripts/, assets/, examples/)
    lessons/<file>.json      lessons in the existing Wisdom pack format ("trigami-wisdom-pack", version 1)
The manifest lists EVERY file of the pack with its size and sha256, grouped in items; the files present must match that list exactly
(an extra or a missing file refuses the pack). The signature is Ed25519 over DOMAIN + the raw manifest bytes (as in licensing/token.py:
the bytes as stored, never a re-encoding); the manifest is parsed only after the signature passed.

Trust: a signature counts only when its key is in the trusted list: the built-in list (EMPTY in this build) or the list kept in the
config home, which only this computer's own screen can add to and whose every entry carries a MAC made with the Wisdom approval key
(a program that can only write files cannot add its own key). The publisher name shown for a trusted pack is the name stored with the key,
never the pack's own claim; if the two differ the pack is refused.

Installing: every skill and lesson arrives PENDING (this module never approves anything), through the stores' own import code, which runs
the same hidden-text and injection checks as web text. Verification happens on bytes read ONCE into memory; what is installed is written
from those bytes, never re-read from the folder the user pointed at.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import stat
import threading
import time
import unicodedata
import uuid
import zipfile
from pathlib import Path

from .fsutil import read_json, write_atomic

DOMAIN = b"trigami-pack-v1\n"
KEY_MAC_DOMAIN = b"trigami-catalog-key-v1\n"
LEDGER_MAC_DOMAIN = b"trigami-catalog-ledger-v1\n"
FORMAT = "trigami-catalog-pack"
MANIFEST = "manifest.json"
SIGNATURE = "manifest.sig"

MAX_MANIFEST = 64 * 1024
MAX_SIG = 2048
MAX_FILE = 2 * 1024 * 1024        # one file; the skill and lesson stores apply their own, smaller limits afterwards
MAX_TOTAL = 8 * 1024 * 1024       # all files of a pack, counted as they are read
MAX_ENTRIES = 300
MAX_ITEMS = 120
MAX_PACK_FILE = 6 * 1024 * 1024   # a zip file on disk
MAX_UPLOAD = 8 * 1024 * 1024        # an uploaded zip (the two routes accept a 20 MB request body: 8 MB as base64 is about 11 MB)
MAX_LESSONS_FILE = 1_000_000
MAX_KEYS = 50

# The publisher keys that ship with Trigami. EMPTY in this build: no key of ours exists yet. Entries would be
# {"name": "...", "key": "<base64url of the 32 raw bytes>"}.
BUILTIN_KEYS: tuple = ()

_PACK_ID = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}")
_SHA = re.compile(r"[0-9a-f]{64}")
_B64 = re.compile(r"[A-Za-z0-9_-]+")
_lock = threading.RLock()


class PackError(Exception):
    """A pack that cannot be used. The message is a plain sentence for the person."""


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def canonical_manifest(manifest: dict) -> bytes:
    """The bytes a publisher writes as manifest.json and signs. Used by the pack-building tool and the tests."""
    return _canon(manifest)


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64u_decode(text: str) -> bytes:
    if not isinstance(text, str) or not _B64.fullmatch(text) or len(text) > 400:
        raise PackError("The signature file is not valid.")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise PackError("The signature file is not valid.") from None


def fingerprint(raw_key: bytes) -> str:
    """sha256 of the 32 raw public key bytes, 64 lowercase hex characters."""
    return hashlib.sha256(raw_key).hexdigest()


def show_fingerprint(fp: str) -> str:
    """Groups of 8 so a person can compare it by eye: AB12CD34 EF56...."""
    return " ".join(fp[i:i + 8] for i in range(0, len(fp), 8)).upper()


def _public(raw_b64u: str):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    raw = b64u_decode(raw_b64u)
    if len(raw) != 32:
        raise PackError("A publisher key must be 32 bytes.")
    try:
        return Ed25519PublicKey.from_public_bytes(raw), raw
    except ValueError:
        raise PackError("That is not a valid publisher key.") from None


def _text(x, n: int, what: str, *, empty_ok: bool = False) -> str:
    """A manifest string: plain text, no control, hidden or format characters (those would be a way to hide something)."""
    if not isinstance(x, str) or (not x.strip() and not empty_ok) or len(x) > n:
        raise PackError(f"The pack's {what} is missing or too long.")
    for ch in x:
        if unicodedata.category(ch) in ("Cc", "Cf", "Co", "Cn", "Cs", "Zl", "Zp"):
            raise PackError(f"The pack's {what} has hidden or control characters.")
    return x.strip()


# ---- the trusted keys (this computer only) --------------------------------------------------------------------------------------
def _dir(home) -> Path:
    return Path(home) / "catalog"


def _mac(entry: dict) -> str:
    from .wisdom import wisdom_key
    body = _canon({"name": entry["name"], "key": entry["key"], "added": entry["added"]})
    return hmac.new(wisdom_key(), KEY_MAC_DOMAIN + body, hashlib.sha256).hexdigest()


def _entry_ok(e) -> bool:
    try:
        return (isinstance(e, dict) and isinstance(e.get("name"), str) and isinstance(e.get("key"), str) and isinstance(e.get("added"), str)
                and isinstance(e.get("mac"), str) and hmac.compare_digest(e["mac"], _mac(e)))
    except Exception:
        return False


def _read_json(path: Path, cap: int = 262144):
    return read_json(path, None, max_bytes=cap)


def _write_json(path: Path, data) -> None:
    write_atomic(path, json.dumps(data, indent=1, sort_keys=True), mode=None, newline=None)


def trusted_keys(home) -> tuple[list[dict], int]:
    """(entries, ignored): every trusted publisher as {name, key, fingerprint, builtin}. `ignored` counts local entries whose MAC does not
    verify (written by something other than this computer's own screen): they are not trusted."""
    out: list[dict] = []
    for b in BUILTIN_KEYS:
        try:
            _pub, raw = _public(b["key"])
            out.append({"name": b["name"], "key": b["key"], "fingerprint": fingerprint(raw), "builtin": True, "added": ""})
        except Exception:
            continue
    data = _read_json(_dir(home) / "trusted_keys.json")
    ignored = 0
    for e in (data.get("keys") if isinstance(data, dict) and isinstance(data.get("keys"), list) else []):
        if not _entry_ok(e):
            ignored += 1
            continue
        try:
            _pub, raw = _public(e["key"])
        except PackError:
            ignored += 1
            continue
        out.append({"name": e["name"], "key": e["key"], "fingerprint": fingerprint(raw), "builtin": False, "added": e["added"]})
    return out, ignored


def add_key(home, name: str, key_b64u: str) -> dict:
    """Trust a publisher key. The caller (the route) has already checked that the request is from this computer's own screen."""
    name = _text(name, 60, "publisher name")
    _pub, raw = _public(key_b64u.strip() if isinstance(key_b64u, str) else "")
    fp = fingerprint(raw)
    with _lock:
        have, _ig = trusted_keys(home)
        if any(k["fingerprint"] == fp for k in have):
            raise PackError("That publisher key is already trusted.")
        def _nk(x: str) -> str:
            return _skills().collision_key(" ".join(str(x).split()))
        same = [k for k in have if _nk(k["name"]) == _nk(name)]
        if same:  # a look-alike with the same name must not sit beside the key you already trust
            raise PackError(f"You already trust a publisher named {same[0]['name']} (key {show_fingerprint(same[0]['fingerprint'])}). "
                            f"This is a different key ({show_fingerprint(fp)}). Stop trusting the old one first if it really changed.")
        if sum(1 for k in have if not k["builtin"]) >= MAX_KEYS:
            raise PackError(f"At most {MAX_KEYS} publisher keys can be trusted. Remove one first.")
        data = _read_json(_dir(home) / "trusted_keys.json")
        keep = [e for e in (data.get("keys") if isinstance(data, dict) and isinstance(data.get("keys"), list) else []) if _entry_ok(e)]
        entry = {"name": name, "key": b64u_encode(raw), "added": time.strftime("%Y-%m-%d", time.gmtime())}
        entry["mac"] = _mac(entry)
        _write_json(_dir(home) / "trusted_keys.json", {"keys": keep + [entry]})
    return {"name": name, "fingerprint": fp}


def remove_key(home, fp: str) -> bool:
    with _lock:
        data = _read_json(_dir(home) / "trusted_keys.json")
        keys = data.get("keys") if isinstance(data, dict) and isinstance(data.get("keys"), list) else []
        keep, gone = [], False
        for e in keys:
            if not _entry_ok(e):
                continue  # an entry that fails its MAC is dropped on the next write
            try:
                _p, raw = _public(e["key"])
            except PackError:
                continue
            if fingerprint(raw) == fp:
                gone = True
            else:
                keep.append(e)
        if gone:
            _write_json(_dir(home) / "trusted_keys.json", {"keys": keep})
        return gone


# ---- reading a pack into memory -------------------------------------------------------------------------------------------------
def _skills():
    from . import skills
    return skills


def _read_folder(root: Path) -> dict[str, bytes]:
    sk = _skills()
    try:
        st = os.lstat(root)
    except OSError:
        raise PackError("That folder cannot be read.") from None
    if sk.is_link_stat(st):
        raise PackError("Refused: the pack folder is a link or junction.")
    files: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    for rel, p, _st, kind in sk._walk(root):
        why = sk.bad_member(rel)
        if why:
            raise PackError(f"Refused: the pack has {why}.")
        if kind in ("link", "other"):
            raise PackError(f"Refused: {rel[:80]} is a link, junction or special file.")
        key = sk.collision_key(rel)
        if key in seen:
            raise PackError(f"Refused: two names differ only by letter case or composition ({rel[:80]}).")
        seen.add(key)
        if kind == "dir":
            continue
        if len(files) >= MAX_ENTRIES:
            raise PackError(f"Refused: the pack has more than {MAX_ENTRIES} files.")
        try:
            with open(p, "rb") as fh:
                data = sk._read_capped(fh, MAX_MANIFEST if rel == MANIFEST else MAX_FILE)
        except sk.Refused:
            raise PackError(f"Refused: {rel[:80]} is larger than a pack file may be.") from None
        except OSError:
            raise PackError(f"{rel[:80]} could not be read.") from None
        total += len(data)
        if total > MAX_TOTAL:
            raise PackError(f"Refused: the pack is larger than {MAX_TOTAL // (1024 * 1024)} MB in all.")
        files[rel] = data
    return files


def _read_zip(src) -> dict[str, bytes]:
    sk = _skills()
    try:
        if not zipfile.is_zipfile(src):
            raise PackError("That is not a pack: it is not a zip file or a folder.")
        if hasattr(src, "seek"):
            src.seek(0)
        zf = zipfile.ZipFile(src)
    except (zipfile.BadZipFile, OSError):
        raise PackError("That zip file cannot be read.") from None
    files: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise PackError(f"Refused: the zip has more than {MAX_ENTRIES} entries.")
        for info in infos:
            raw = info.orig_filename
            why = sk.bad_member(raw)
            if why:
                raise PackError(f"Refused: the pack has {why}.")
            if info.flag_bits & 0x1:
                raise PackError("Refused: the zip has an encrypted entry.")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise PackError(f"Refused: {raw[:80]} is a link inside the zip.")
            key = sk.collision_key(raw)
            if key in seen:
                raise PackError(f"Refused: two names differ only by letter case or composition ({raw[:80]}).")
            seen.add(key)
            if raw.endswith("/"):
                continue
            try:
                with zf.open(info) as fh:
                    data = sk._read_capped(fh, MAX_MANIFEST if raw == MANIFEST else MAX_FILE)
            except sk.Refused:
                raise PackError(f"Refused: {raw[:80]} is larger than a pack file may be.") from None
            except (zipfile.BadZipFile, OSError, RuntimeError, EOFError, NotImplementedError, ValueError):
                raise PackError("That zip file is damaged.") from None
            total += len(data)
            if total > MAX_TOTAL:
                raise PackError(f"Refused: the pack is larger than {MAX_TOTAL // (1024 * 1024)} MB in all.")
            files[raw] = data
    return files


def read_pack(path: Path | str | None = None, data: bytes | None = None) -> dict[str, bytes]:
    """Read a pack (a folder, a zip file, or the bytes of a zip) once, into memory, with every size counted as it arrives."""
    if data is not None:
        if len(data) > MAX_UPLOAD:
            raise PackError("That file is too large to upload. Choose it by its path on this computer instead.")
        return _read_zip(io.BytesIO(data))
    p = Path(path)
    sk = _skills()
    try:
        st = os.lstat(p)
    except OSError:
        raise PackError("That path cannot be read.") from None
    if sk.is_link_stat(st):
        raise PackError("Refused: the path is a link or junction.")
    if stat.S_ISDIR(st.st_mode):
        return _read_folder(p)
    if stat.S_ISREG(st.st_mode):
        if st.st_size > MAX_PACK_FILE:
            raise PackError(f"Refused: the file is larger than {MAX_PACK_FILE // (1024 * 1024)} MB.")
        try:
            with open(p, "rb") as fh:
                return _read_zip(io.BytesIO(fh.read(MAX_PACK_FILE + 1)))
        except OSError:
            raise PackError("That file cannot be read.") from None
    raise PackError("That is not a folder or a zip file.")


# ---- verifying ------------------------------------------------------------------------------------------------------------------
def _no_dupes(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError("duplicate key")
        d[k] = v
    return d


def _bad_const(_x):
    raise ValueError("not a JSON number")


def _parse_manifest(raw: bytes) -> dict:
    try:
        m = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dupes, parse_constant=_bad_const)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise PackError("The pack's manifest cannot be read.") from None
    if not isinstance(m, dict) or m.get("format") != FORMAT or m.get("version") != 1:
        raise PackError("That is not a Trigami skill and lesson pack (or it is for a different version).")
    return m


def _check_manifest(m: dict) -> dict:
    """The manifest's fields, checked and cleaned. Item files are listed as (path, size, sha256)."""
    sk = _skills()
    out = {"pack_id": "", "name": "", "pack_version": "", "publisher": "", "created": "", "description": "", "items": []}
    pid = m.get("pack_id")
    if not isinstance(pid, str) or not _PACK_ID.fullmatch(pid):
        raise PackError("The pack's id is missing or not valid.")
    out["pack_id"] = pid
    out["name"] = _text(m.get("name"), 80, "name")
    out["pack_version"] = _text(m.get("pack_version"), 30, "version")
    pub = m.get("publisher")
    out["publisher"] = _text(pub.get("name") if isinstance(pub, dict) else None, 80, "publisher name")
    out["created"] = _text(m.get("created"), 40, "date")
    out["description"] = _text(m.get("description", ""), 400, "description", empty_ok=True)
    items = m.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
        raise PackError(f"The pack must list 1 to {MAX_ITEMS} items.")
    paths: set[str] = set()
    names: set[str] = set()
    for it in items:
        if not isinstance(it, dict):
            raise PackError("An item in the manifest is not valid.")
        kind = it.get("kind")
        files = it.get("files")
        if kind not in ("skill", "lessons") or not isinstance(files, list) or not files or len(files) > sk.MAX_FILES:
            raise PackError("An item in the manifest is not valid.")
        row = {"kind": kind, "name": "", "files": []}
        if kind == "skill":
            name = it.get("name")
            if not isinstance(name, str) or not sk.NAME_RE.match(name):
                raise PackError("A skill in the manifest has a name that is not valid.")
            if name in names:
                raise PackError(f"The pack lists the skill {name} twice.")
            names.add(name)
            row["name"] = name
            prefix = f"skills/{name}/"
        else:
            prefix = "lessons/"
            row["name"] = _text(it.get("name", "lessons"), 60, "lessons name")
            if len(files) != 1:
                raise PackError("A lessons item is one file.")
        for f in files:
            if not isinstance(f, dict):
                raise PackError("A file in the manifest is not valid.")
            path, size, sha = f.get("path"), f.get("size"), f.get("sha256")
            if (not isinstance(path, str) or sk.bad_member(path) or not path.startswith(prefix) or len(path) <= len(prefix)
                    or isinstance(size, bool) or not isinstance(size, int) or size < 0 or size > MAX_FILE
                    or not isinstance(sha, str) or not _SHA.fullmatch(sha)):
                raise PackError("A file in the manifest is not valid.")
            if kind == "lessons" and (not path.endswith(".json") or "/" in path[len(prefix):]):
                raise PackError("A lessons file must be a .json file in the lessons folder.")
            if path in paths:
                raise PackError("The pack lists the same file twice.")
            paths.add(path)
            row["files"].append({"path": path, "size": size, "sha256": sha})
        out["items"].append(row)
    return out


def verify(files: dict[str, bytes], home) -> dict:
    """Check a pack that was read into memory. Never raises for a bad pack: returns {"status", "problems", ...}.
    status is "trusted" (valid signature by a trusted publisher), "unknown_publisher" (valid signature, key not trusted), "unsigned"
    (no signature file) or "invalid" (anything wrong: a bad signature, a changed or extra or missing file, a bad path or size).
    Only "trusted" may be installed normally; "unsigned" and "unknown_publisher" only as untrusted, from this computer's own screen."""
    rep = {"status": "invalid", "problems": [], "pack_id": "", "name": "", "pack_version": "", "publisher": "", "claimed_publisher": "",
           "created": "", "description": "", "fingerprint": "", "public_key": "", "manifest_sha256": "", "items": [], "ignored_keys": 0}

    def fail(msg: str) -> dict:
        rep["status"] = "invalid"
        rep["problems"].append(msg)
        return rep

    raw = files.get(MANIFEST)
    if raw is None:
        return fail("There is no manifest.json, so this is not a skill and lesson pack.")
    if len(raw) > MAX_MANIFEST:
        return fail("The manifest is too large.")
    rep["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
    signed = SIGNATURE in files
    entry = None
    try:
        if signed:
            sig_raw = files[SIGNATURE]
            if len(sig_raw) > MAX_SIG:
                raise PackError("The signature file is not valid.")
            try:
                sj = json.loads(sig_raw.decode("utf-8"), object_pairs_hook=_no_dupes)
            except (UnicodeDecodeError, ValueError):
                raise PackError("The signature file is not valid.") from None
            if not isinstance(sj, dict) or not isinstance(sj.get("key"), str) or not isinstance(sj.get("sig"), str):
                raise PackError("The signature file is not valid.")
            pub, rawkey = _public(sj["key"])
            sig = b64u_decode(sj["sig"])
            from cryptography.exceptions import InvalidSignature
            try:
                pub.verify(sig, DOMAIN + raw)
            except InvalidSignature:
                raise PackError("The signature does not match the manifest: the pack was changed after it was signed, or it was signed with a different key.") from None
            rep["fingerprint"] = fingerprint(rawkey)
            rep["public_key"] = b64u_encode(rawkey)
            keys, rep["ignored_keys"] = trusted_keys(home)
            entry = next((k for k in keys if k["fingerprint"] == rep["fingerprint"]), None)
        m = _check_manifest(_parse_manifest(raw))
    except PackError as exc:
        return fail(str(exc))
    for k in ("pack_id", "name", "pack_version", "created", "description"):
        rep[k] = m[k]
    rep["claimed_publisher"] = m["publisher"]
    rep["publisher"] = m["publisher"]
    listed = {f["path"]: f for it in m["items"] for f in it["files"]}
    have = {p for p in files if p not in (MANIFEST, SIGNATURE)}
    extra, missing = sorted(have - set(listed)), sorted(set(listed) - have)
    if extra:
        return fail(f"The pack has a file the manifest does not list ({extra[0][:80]}). Nothing was installed.")
    if missing:
        return fail(f"The pack is missing a file the manifest lists ({missing[0][:80]}).")
    for path, f in listed.items():
        data = files[path]
        if len(data) != f["size"] or hashlib.sha256(data).hexdigest() != f["sha256"]:
            return fail(f"The file {path[:80]} was changed: it does not match the manifest.")
    if entry is not None:
        if entry["name"] != m["publisher"]:
            return fail(f"The pack says it is from \"{m['publisher'][:60]}\", but the key it was signed with belongs to \"{entry['name'][:60]}\".")
        rep["publisher"] = entry["name"]
    rep["status"] = "unsigned" if not signed else ("trusted" if entry is not None else "unknown_publisher")
    rep["items"] = m["items"]
    return rep


# ---- scanning (what is inside, never running it) --------------------------------------------------------------------------------
def _stage_root(home) -> Path:
    d = _dir(home) / ".stage"
    d.mkdir(parents=True, exist_ok=True)
    sk = _skills()
    for p in (_dir(home), d):  # a link or junction here could send the staged files somewhere else
        try:
            if sk.is_link_stat(os.lstat(p)):
                raise PackError("Trigami's staging folder is a link, so the pack was not opened.")
        except OSError:
            raise PackError("Trigami's staging folder cannot be checked, so the pack was not opened.") from None
    return d


def _stage_skill(stage: Path, files: dict[str, bytes], item: dict) -> Path:
    base = f"skills/{item['name']}/"
    root = stage / item["name"]
    root.mkdir(parents=True)
    for f in item["files"]:
        rel = f["path"][len(base):]
        target = root.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(files[f["path"]])
    return root


def _rm(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _lessons_of(raw: bytes) -> tuple[list, str]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return [], "that lessons file is not valid JSON"
    from .wisdom import PACK_FORMAT, PACK_MAX_LESSONS
    if (not isinstance(data, dict) or data.get("format") != PACK_FORMAT or data.get("version") != 1
            or not isinstance(data.get("lessons"), list) or len(data["lessons"]) > PACK_MAX_LESSONS or len(raw) > MAX_LESSONS_FILE):
        return [], "that is not a Wisdom lessons file"
    return data["lessons"], ""


def scan(files: dict[str, bytes], rep: dict, home) -> dict:
    """Add to each item of a verified report what the stores' own checks say: for a skill whether it passes (hidden text, injection
    wording, file rules) and whether it has scripts or commands; for lessons how many pass. Runs nothing."""
    from .wisdom import check_text
    sk = _skills()
    stage = _stage_root(home) / uuid.uuid4().hex
    try:
        stage.mkdir()
        for it in rep["items"]:
            it["ok"], it["why"], it["has_code"], it["code_reasons"], it["count"], it["refused"] = True, "", False, [], 0, 0
            if it["kind"] == "skill":
                root = _stage_skill(stage, files, it)
                ok, why = sk.check_skill(root, typed=False, imported=True)
                if ok:
                    info = sk.front_info((root / "SKILL.md").read_bytes().decode("utf-8", "replace"))
                    if info["name"] != it["name"]:
                        ok, why = False, "its SKILL.md names a different skill than the manifest does"
                    it["description"] = " ".join(str(info["description"]).split())[:200]
                    it["has_code"], it["code_reasons"] = sk.has_code(root)
                    it["code_reasons"] = [" ".join(str(r).split())[:160] for r in it["code_reasons"]][:8]
                it["ok"], it["why"] = ok, str(why)[:200]
                it["file_count"] = len(it["files"])
            else:
                lessons, why = _lessons_of(files[it["files"][0]["path"]])
                if why:
                    it["ok"], it["why"] = False, why
                    continue
                it["count"] = len(lessons)
                for x in lessons:
                    bad = (not isinstance(x, dict) or not isinstance(x.get("problem"), str) or not isinstance(x.get("fix"), str)
                           or bool(check_text(f"{x['problem']} {x['fix']}".strip())))
                    it["refused"] += 1 if bad else 0
                it["ok"] = it["count"] > it["refused"]
                if not it["ok"]:
                    it["why"] = "none of its lessons passed the checks"
                it["examples"] = [" ".join(str(x.get("problem", "")).split())[:100] for x in lessons[:3] if isinstance(x, dict)]
    finally:
        _rm(stage)
    return rep


def inspect(home, path=None, data=None) -> dict:
    """Everything the person is shown before installing: the verification result and the scan of each item."""
    try:
        files = read_pack(path, data)
    except PackError as exc:
        return {"status": "invalid", "problems": [str(exc)], "items": [], "pack_id": "", "name": "", "pack_version": "", "publisher": "",
                "claimed_publisher": "", "created": "", "description": "", "fingerprint": "", "manifest_sha256": "", "ignored_keys": 0}
    rep = verify(files, home)
    if rep["status"] != "invalid":
        scan(files, rep, home)
    rep["installed"] = rep["pack_id"] in installed_packs(home)
    return rep


# ---- the ledger ----------------------------------------------------------------------------------------------------------------
def _ledger_path(home) -> Path:
    return _dir(home) / "installed.json"


def _read_ledger(home) -> dict:
    d = _read_json(_ledger_path(home), 4_000_000)
    packs = d.get("packs") if isinstance(d, dict) else None
    return packs if isinstance(packs, dict) else {}


def installed_packs(home) -> dict:
    return _read_ledger(home)


def _rec_mac(pack_id: str, rec: dict) -> str:
    from .wisdom import wisdom_key
    body = _canon({"pack_id": pack_id, "record": {k: v for k, v in rec.items() if k != "mac"}})
    return hmac.new(wisdom_key(), LEDGER_MAC_DOMAIN + body, hashlib.sha256).hexdigest()


def _record_ok(pack_id: str, rec) -> bool:
    """True when this record was written by Trigami on this computer (its MAC checks). One that was edited by hand is never used to delete."""
    try:
        return isinstance(rec, dict) and isinstance(rec.get("mac"), str) and hmac.compare_digest(rec["mac"], _rec_mac(pack_id, rec))
    except Exception:
        return False


def _write_ledger(home, ledger: dict, sign: tuple = ()) -> None:
    """Save the ledger. Only the records named in `sign` get a new MAC (the ones Trigami itself just changed); the rest keep theirs, so a
    record that was changed outside Trigami stays unverifiable."""
    for pid in sign:
        if isinstance(ledger.get(pid), dict):
            ledger[pid]["mac"] = _rec_mac(pid, ledger[pid])
    _write_json(_ledger_path(home), {"packs": ledger})


def _norm(t) -> str:
    return " ".join(str(t).lower().split())


def install(home, path=None, data=None, *, expect_sha: str = "", untrusted: bool = False) -> dict:
    """Install a pack: every skill and lesson arrives PENDING, nothing is approved and nothing is run. Raises PackError (a plain sentence)
    when the pack may not be installed. `expect_sha` is the manifest hash the person was shown; `untrusted` is the person's explicit
    choice to install an unsigned pack or one from an unknown publisher (the route allows it only from this computer's own screen)."""
    from .skills import SkillStore
    from .wisdom import Wisdom, check_text
    files = read_pack(path, data)
    rep = verify(files, home)
    if rep["status"] == "invalid":
        raise PackError("This pack cannot be installed: " + (rep["problems"] or ["it did not pass the checks."])[0])
    if expect_sha and expect_sha != rep["manifest_sha256"]:
        raise PackError("The pack changed since you looked at it. Look at it again before installing.")
    if rep["status"] != "trusted" and not untrusted:
        raise PackError("This pack is not signed by a publisher you trust, so Trigami will not install it. "
                        + ("It has no signature at all." if rep["status"] == "unsigned" else "It is signed, but by a publisher that is not on your trusted list."))
    scan(files, rep, home)
    with _lock:
        ledger = _read_ledger(home)
        if rep["pack_id"] in ledger and not ledger[rep["pack_id"]].get("uninstalled"):
            raise PackError("This pack is already installed. Uninstall it first to install it again.")
        store, wis = SkillStore(home), Wisdom(home)
        stage = _stage_root(home) / uuid.uuid4().hex
        skills_added: list[dict] = []
        lessons_added: list[dict] = []
        skipped: list[str] = []
        try:
            stage.mkdir()
            for it in rep["items"]:
                if not it["ok"]:
                    skipped.append(f"{it['kind']} {it['name']}: {it['why']}")
                    continue
                if it["kind"] == "skill":
                    root = _stage_skill(stage, files, it)
                    ok, why, name = store.import_path(root, pack_id=rep["pack_id"], untrusted=rep["status"] != "trusted")  # arrives pending, source imported; the same scans as any import
                    if not ok:
                        skipped.append(f"skill {it['name']}: {why}")
                        continue
                    if not _folder_matches(store.root / name, it):  # the staged copy was read back from disk: check it is still the signed bytes
                        try:
                            store.delete(name)
                        except Exception:
                            pass
                        skipped.append(f"skill {it['name']}: the files changed while they were being installed, so it was not installed")
                        continue
                    skills_added.append({"name": name, "hash": _skills().folder_hash(store.root / name)})
                else:
                    raw = files[it["files"][0]["path"]]
                    lessons, _why = _lessons_of(raw)
                    tag = "pack-" + re.sub(r"[^a-z0-9]+", "-", rep["pack_id"].lower()).strip("-")[:24].rstrip("-")
                    if rep["status"] != "trusted":
                        tag = "untrusted " + tag  # both words come first: a lesson keeps only 8 tag words
                    prepared = []
                    for x in lessons:
                        if isinstance(x, dict) and isinstance(x.get("problem"), str) and isinstance(x.get("fix"), str):
                            y = {k: x[k] for k in ("problem", "fix", "error", "software", "version") if isinstance(x.get(k), str)}
                            y["tags"] = " ".join([tag] + str(x.get("tags") or "").split()) if isinstance(x.get("tags", ""), str) else tag
                            prepared.append(y)
                    res = wis.import_pack({"format": "trigami-wisdom-pack", "version": 1, "lessons": prepared},
                                          pack_id=rep["pack_id"], untrusted=rep["status"] != "trusted")
                    if not res["ok"]:
                        skipped.append(f"lessons {it['name']}: {res['reason']}")
                        continue
                    for lid in res.get("ids") or []:  # exactly the lessons this import added, by id (no matching on text)
                        x = wis.get(lid)
                        if x:
                            lessons_added.append({"id": lid, "label": " ".join(str(x.get("wrong", "")).split())[:100]})
                    skipped.extend(f"lessons {it['name']}: {p}" for p in res["problems"][:5])
                    if res["skipped"] and not res["problems"]:
                        skipped.append(f"lessons {it['name']}: {res['skipped']} already here")
            record = {"name": rep["name"], "pack_version": rep["pack_version"], "publisher": rep["publisher"],
                      "claimed_publisher": rep["claimed_publisher"], "fingerprint": rep["fingerprint"],
                      "trust": "trusted" if rep["status"] == "trusted" else "untrusted", "installed": time.strftime("%Y-%m-%d %H:%M", time.gmtime()),
                      "skills": skills_added, "lessons": lessons_added, "uninstalled": False}
            ledger[rep["pack_id"]] = record
            _write_ledger(home, ledger, (rep["pack_id"],))
        except BaseException:
            for s in skills_added:  # a failed install leaves nothing of itself behind
                try:
                    store.delete(s["name"])
                except Exception:
                    pass
            for l in lessons_added:
                try:
                    wis.delete(l["id"])
                except Exception:
                    pass
            raise
        finally:
            _rm(stage)
    return {"pack_id": rep["pack_id"], "skills": [s["name"] for s in skills_added], "lessons": len(lessons_added), "skipped": skipped[:20],
            "trust": record["trust"], "has_code": [it["name"] for it in rep["items"] if it.get("has_code") and it["kind"] == "skill"]}


def _folder_matches(folder: Path, item: dict) -> bool:
    """The installed skill folder holds exactly the files the manifest lists, with the listed hashes."""
    sk = _skills()
    prefix = f"skills/{item['name']}/"
    want = {f["path"][len(prefix):]: f["sha256"] for f in item["files"]}
    got: dict[str, str] = {}
    for rel, p, _st, kind in sk._walk(folder):
        if kind == "dir":
            continue
        if kind != "file":
            return False
        try:
            got[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        except OSError:
            return False
    return got == want


def _live(home, pack: dict) -> tuple[list[dict], list[dict]]:
    """(removable, remaining): the pack's items as they are now. Removable = still pending and still imported; remaining = approved,
    retired or archived ones (the person removes those), gone ones are left out."""
    from .skills import SkillStore
    from .wisdom import Wisdom, is_verified
    store, wis = SkillStore(home), Wisdom(home)
    removable: list[dict] = []
    remaining: list[dict] = []
    for s in pack.get("skills", []):
        x = store.get(s["name"])
        if not x:
            continue
        row = {"kind": "skill", "id": s["name"], "label": s["name"]}
        try:  # still the very folder this pack installed? (a skill of the same name the person added later is theirs)
            same = bool(s.get("hash")) and _skills().folder_hash(store.root / s["name"]) == s["hash"]
        except Exception:
            same = False
        (removable if same and x.get("status") == "pending" and x.get("source") == "imported" else remaining).append(row)
    for l in pack.get("lessons", []):
        x = wis.get(l["id"])
        if not x:
            continue
        row = {"kind": "lesson", "id": l["id"], "label": l.get("label", "")}
        pend = x.get("status") == "pending" and x.get("source") == "imported" and not is_verified(x)
        (removable if pend else remaining).append(row)
    return removable, remaining


def uninstall(home, pack_id: str) -> dict:
    """Remove the pack's items that are still waiting for approval; list the approved ones for the person to remove themselves."""
    from .skills import SkillStore
    from .wisdom import Wisdom
    with _lock:
        ledger = _read_ledger(home)
        pack = ledger.get(pack_id)
        if not isinstance(pack, dict):
            raise PackError("That pack is not installed.")
        if not _record_ok(pack_id, pack):
            raise PackError("This pack's record was changed outside Trigami, so nothing was removed. Remove its skills and lessons yourself.")
        removable, _rem = _live(home, pack)
        store, wis = SkillStore(home), Wisdom(home)
        removed = 0
        for r in removable:
            try:
                ok = store.delete(r["id"])[0] if r["kind"] == "skill" else wis.delete(r["id"])
            except Exception:
                ok = False
            removed += 1 if ok else 0
        _gone, remaining = _live(home, pack)
        if remaining:
            pack["skills"] = [s for s in pack.get("skills", []) if any(r["kind"] == "skill" and r["id"] == s["name"] for r in remaining)]
            pack["lessons"] = [l for l in pack.get("lessons", []) if any(r["kind"] == "lesson" and r["id"] == l["id"] for r in remaining)]
            pack["uninstalled"] = True
            ledger[pack_id] = pack
        else:
            ledger.pop(pack_id, None)
        _write_ledger(home, ledger, (pack_id,))
    return {"removed": removed, "remaining": remaining[:200]}


def state(home) -> dict:
    """The page's view: the trusted publishers and the installed packs with what is still waiting."""
    keys, ignored = trusted_keys(home)
    packs = []
    with _lock:
        ledger = _read_ledger(home)
    for pid, p in sorted(ledger.items()):
        if not isinstance(p, dict):
            continue
        if not _record_ok(pid, p):  # edited outside Trigami: shown, never used to delete anything
            packs.append({"pack_id": pid, "name": str(p.get("name", ""))[:80], "pack_version": "", "publisher": "", "trust": "untrusted",
                          "installed": "", "uninstalled": False, "waiting": 0, "kept": [], "changed_outside": True})
            continue
        try:
            removable, remaining = _live(home, p)
        except Exception:
            removable, remaining = [], []
        if p.get("uninstalled") and not removable and not remaining:  # the person removed what was kept: the record is finished
            with _lock:
                cur = _read_ledger(home)
                if cur.pop(pid, None) is not None:
                    _write_ledger(home, cur)
            continue
        packs.append({"pack_id": pid, "name": p.get("name", ""), "pack_version": p.get("pack_version", ""), "publisher": p.get("publisher", ""),
                      "trust": p.get("trust", "untrusted"), "installed": p.get("installed", ""), "uninstalled": bool(p.get("uninstalled")),
                      "waiting": len(removable), "kept": remaining[:200]})
    return {"keys": [{"name": k["name"], "fingerprint": k["fingerprint"], "shown": show_fingerprint(k["fingerprint"]), "builtin": k["builtin"],
                      "added": k["added"]} for k in keys], "ignored_keys": ignored, "builtin_keys": len(BUILTIN_KEYS), "packs": packs}
