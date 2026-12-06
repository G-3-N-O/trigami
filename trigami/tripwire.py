"""A tripwire for changes made outside Trigami (build 66, design D2).

What it is: a tripwire for ORDINARY tampering, not a guarantee. A program that runs as the same Windows account can read the same
keys this module uses, so it can forge anything this module can check. What it catches is a file or a database row that something
else edited, added or flipped: a lesson, a skill, a Memory fact, a saved picture, a trusted camera, a sensitive setting, a model's
`own_hardware` flag, an enabled machine.

How it works
- Every write Trigami itself makes to a protected item is blessed: the store's own write path calls `begin()` (a snapshot taken
  under the store's lock) and `finish()` (what changed during the write). The ledger (`tw_log`, a hash chain; `tw_state`, the latest
  record per item; `tw_head`) lives in `wisdom.sqlite3` in its own tables, so the schema version is unchanged and 1.12.0 ignores
  it. The head (counter and MAC) is also kept in the OS secret store; without one the ledger is database-only (`notice()["store"]`).
- Only an item that matched before the write and changed during it, or one created during it, is blessed. An item that already
  differed from the ledger, or that has no record, stays flagged even if the same write touches it. Only Approve or Delete clears it.
- A flagged item is held back, never written back: `held(home, kind)` is what the use points filter on (lesson hints, skill hints
  and view, Memory facts, saved pictures, cameras). A flagged setting reads as its last blessed value, or a safe default, and never
  as anything looser than what the user last chose.
- Quiet cases: a first start (no ledger yet) baselines silently; a rollback to 1.12.0 raises nothing there; Trigami's own writes,
  imports and restores through Trigami are blessed as they happen. A whole database moved back in time (the head behind the secret
  store's head) is one question. Changes made while an older version ran are one grouped question.

Everything here fails open for Trigami's own work (an error means "no information", never a blocked write or run) and fails safe
for the held set (an unreadable ledger holds nothing back but says so in the notice)."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

KINDS = ("lesson", "skill", "fact", "picture", "camera", "setting", "remote", "machine", "model", "desktop")
LOCAL_ONLY_KINDS = frozenset({"setting", "remote", "machine", "camera", "model", "picture", "desktop"})  # approve and delete: this computer's screen only
# Build 77: vault_ext, vault_visible, vault_unattended and vault_braveheart are new protected settings (default "0"). Rollback to build 69 (1.15.x):
# its vault never reads the four keys, so it works with its own rules. Before any of them was ever turned on nothing is flagged. Once one
# has a ledger record (it was turned on, even if off again), 1.15.x lists it as a held "setting" item on its tripwire screen that its Accept
# cannot clear (its snapshot never includes the key). Harmless (nothing reads it) and gone again on 1.16.0; noted in the rollback text.
SETTING_KEYS = ("auto_approve", "skill_draft_mode", "enabled", "self_review", "trust_home_network", "vault_enabled", "vault_ext", "vault_visible", "vault_unattended", "vault_braveheart", "desktop_control", "graph_config_digest", "office_trusted_folders", "office_braveheart_mode")
SETTING_RANK = {"off": 0, "safe": 1, "all": 2}
SETTING_DEFAULT = {"auto_approve": "off", "skill_draft_mode": "ask", "enabled": "0", "self_review": "0", "trust_home_network": "0", "vault_enabled": "0", "vault_ext": "0", "vault_visible": "0", "vault_unattended": "0", "vault_braveheart": "0", "desktop_control": "0", "office_trusted_folders": "[]", "office_braveheart_mode": "ask"}  # only when no blessed value is known
HOLD_ALL = "*"  # a key in a held() answer that means "everything of this kind"
FAIL_CLOSED = frozenset({"setting", "remote", "model", "machine", "desktop"})  # an error while checking these holds everything of the kind
RECHECK_S = 0.5  # how long a held-set answer is reused before the files are looked at again
_TABLES = (
    "CREATE TABLE IF NOT EXISTS tw_log(counter INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, hash TEXT NOT NULL, "
    "val TEXT, at REAL NOT NULL, prev TEXT NOT NULL, mac TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS tw_state(kind TEXT NOT NULL, key TEXT NOT NULL, hash TEXT NOT NULL, val TEXT, counter INTEGER NOT NULL, "
    "mac TEXT NOT NULL, PRIMARY KEY(kind, key))",
    "CREATE TABLE IF NOT EXISTS tw_head(id INTEGER PRIMARY KEY CHECK (id = 1), counter INTEGER NOT NULL, mac TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS tw_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)
FORMAT = 1  # the ledger's format number (kept in tw_meta); a future change of the hashes can migrate by it
LOG_KEEP = 1000
LOG_PRUNE_AT = 3000
LOG_MARGIN = 100  # the kept tail always holds at least (live items + this many) records

class _Held(dict):
    """{key: why}; when it holds HOLD_ALL every key counts as held (`key in held` is true for any key)."""

    def __contains__(self, k):
        return dict.__contains__(self, HOLD_ALL) or dict.__contains__(self, k)


_lock = threading.RLock()
_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_store_override: list = []  # [store or None] when a test installed one


# ---- the secret store the head is mirrored to ------------------------------------------------------------------------------
def use_store(store) -> None:
    """Tests install a fake store (or None for "this computer has no OS store")."""
    _store_override[:] = [store]


class _MemoryStore:
    """What a test process gets when nothing was installed: never the real OS secret store. It is not a store the user can rely on, so the
    notice says "no secret store" while it is in use."""

    def __init__(self):
        self.d: dict[str, str] = {}

    def get(self, account):
        return self.d.get(account)

    def set(self, account, value):
        self.d[account] = value

    def delete(self, account):
        self.d.pop(account, None)


_memory_store = _MemoryStore()


def _store():
    if _store_override:
        return _store_override[0]
    if os.environ.get("TRIGAMI_TEST_MEMORY_STORE") and not _frozen():  # set by the test suite (conftest.py); a packaged build ignores it
        return _memory_store
    try:
        from .providers import keystore
        return keystore.store()
    except Exception:
        return None


def _account(home) -> str:
    return "tripwire-head:" + hashlib.sha256(str(Path(home).resolve()).encode("utf-8", "replace")).hexdigest()[:16]


def _frozen() -> bool:
    try:
        from .frozen import is_frozen
        return bool(is_frozen())
    except Exception:
        return True  # unknown: behave like a packaged build


def store_is_real() -> bool:
    """True only for an OS secret store (not none, not the in-memory stand-in)."""
    st = _store()
    if isinstance(st, _MemoryStore):
        import logging
        logging.getLogger("trigami.tripwire").warning("the tripwire head is kept in memory only (a test run or no OS secret store)")
        return False
    return st is not None


def _store_head(home) -> tuple[int, str] | None:
    st = _store()
    if st is None:
        return None
    try:
        v = st.get(_account(home))
        if not v:
            return None
        c, _, m = v.partition(":")
        return int(c), m
    except Exception:
        return None


def _mirror(home, counter: int, mac: str) -> bool:
    st = _store()
    if st is None:
        return False
    try:
        st.set(_account(home), f"{counter}:{mac}")
        return True
    except Exception:
        return False


# ---- the MACs --------------------------------------------------------------------------------------------------------------
def _key() -> bytes:
    from .wisdom import wisdom_key
    return wisdom_key()


def _chain_mac(prev: str, counter: int, kind: str, key: str, h: str, val: str | None) -> str:
    msg = "\x00".join(("tw1", prev, str(counter), kind, key, h, val or "")).encode("utf-8", "replace")
    return hmac.new(_key(), msg, hashlib.sha256).hexdigest()


def _state_mac(db_id: str, kind: str, key: str, h: str, val: str | None, counter: int) -> str:
    msg = "\x00".join(("tw1s", db_id, kind, key, h, val or "", str(counter))).encode("utf-8", "replace")
    return hmac.new(_key(), msg, hashlib.sha256).hexdigest()


def _sha(*parts) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode("utf-8", "replace") + b"\x00")
    return h.hexdigest()


# ---- the database ----------------------------------------------------------------------------------------------------------
def _connect(home):
    from . import wisdom_db
    return wisdom_db.connect(home)


def _has_db(home) -> bool:
    """No ledger is made in a home that has no Wisdom database yet (the first start there baselines everything anyway)."""
    from . import wisdom_db
    return wisdom_db.db_path(home).exists()


def _ensure_tables(c) -> None:
    for s in _TABLES:
        c.execute(s)


def _db_id(c) -> str:
    """The ledger's own id (its MACs are bound to it); separate from the settings MAC's `db_id` so making one never changes the other."""
    v = _meta_get(c, "tw_id")
    if not v:
        c.execute("INSERT OR IGNORE INTO tw_meta(key, value) VALUES('tw_id', ?)", (os.urandom(16).hex(),))
        v = _meta_get(c, "tw_id")
    return v


def _head(c) -> tuple[int, str] | None:
    try:
        r = c.execute("SELECT counter, mac FROM tw_head WHERE id=1").fetchone()
    except sqlite3.Error:
        return None
    return (int(r[0]), str(r[1])) if r else None


def _meta_get(c, key: str, default: str = "") -> str:
    try:
        r = c.execute("SELECT value FROM tw_meta WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return r[0] if r else default


def _meta_set(c, key: str, value: str) -> None:
    c.execute("INSERT INTO tw_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def _states(c, db_id: str, kinds=None) -> dict[str, dict[str, tuple[str, str | None, int]]]:
    """{kind: {key: (hash, val, counter)}} from the rows whose own MAC verifies; a row with a wrong MAC is ignored (the item then has
    no record and is flagged)."""
    out: dict[str, dict] = {}
    try:
        rows = c.execute("SELECT kind, key, hash, val, counter, mac FROM tw_state").fetchall()
        latest = {(r[0], r[1]): int(r[2]) for r in c.execute("SELECT kind, key, MAX(counter) FROM tw_log GROUP BY kind, key")}
    except sqlite3.Error:
        return out
    for r in rows:
        if kinds is not None and r[0] not in kinds:
            continue
        # the row's own MAC must verify AND it must be the latest log record for that item (a row put back from an older ledger, or
        # one whose record is gone, is not trusted; prune refreshes the live ones before it drops old records)
        if latest.get((r[0], r[1])) == int(r[4]) and hmac.compare_digest(str(r[5]), _state_mac(db_id, r[0], r[1], r[2], r[3], int(r[4]))):
            out.setdefault(r[0], {})[r[1]] = (r[2], r[3], int(r[4]))
    return out


def _append(c, db_id: str, kind: str, key: str, h: str, val: str | None, counter: int | None = None) -> tuple[int, str]:
    """One ledger record (inside the caller's transaction). An empty hash records a deletion. `counter` lets a trusted restore jump
    past the secret store's head in ONE record."""
    head = _head(c) or (0, "")
    counter = max(head[0] + 1, counter or 0)
    mac = _chain_mac(head[1], counter, kind, key, h, val)
    c.execute("INSERT INTO tw_log(counter, kind, key, hash, val, at, prev, mac) VALUES(?,?,?,?,?,?,?,?)",
              (counter, kind, key, h, val, time.time(), head[1], mac))
    if h:
        c.execute("INSERT INTO tw_state(kind, key, hash, val, counter, mac) VALUES(?,?,?,?,?,?) ON CONFLICT(kind, key) DO UPDATE SET "
                  "hash=excluded.hash, val=excluded.val, counter=excluded.counter, mac=excluded.mac",
                  (kind, key, h, val, counter, _state_mac(db_id, kind, key, h, val, counter)))
    else:
        c.execute("DELETE FROM tw_state WHERE kind=? AND key=?", (kind, key))
    c.execute("INSERT INTO tw_head(id, counter, mac) VALUES(1, ?, ?) ON CONFLICT(id) DO UPDATE SET counter=excluded.counter, mac=excluded.mac",
              (counter, mac))
    return counter, mac


def _prune(c, db_id: str) -> None:
    """Drop the oldest log records, never the newest record of an item that is still live. The kept tail is as long as the live items
    plus a margin (so the records refreshed below always stay inside it), and the log is pruned only when it is twice that long."""
    live = c.execute("SELECT COUNT(*) FROM tw_state").fetchone()[0]
    keep = max(LOG_KEEP, live + LOG_MARGIN)
    n = c.execute("SELECT COUNT(*) FROM tw_log").fetchone()[0]
    if n > max(LOG_PRUNE_AT, keep * 2):
        cut = c.execute("SELECT MAX(counter) FROM tw_log").fetchone()[0] - keep
        # an item whose newest record is about to be dropped gets a fresh one first, so it is still trusted afterwards
        for kind, key, h, val in c.execute("SELECT kind, key, hash, val FROM tw_state WHERE counter <= ?", (cut,)).fetchall():
            _append(c, db_id, kind, key, h, val)
        cut = c.execute("SELECT MAX(counter) FROM tw_log").fetchone()[0] - keep
        c.execute("DELETE FROM tw_log WHERE counter <= ?", (cut,))


_chain_cache: dict[str, tuple[tuple | None, bool]] = {}


def _chain_ok_cached(home, c) -> bool:
    """The chain check, repeated only when the head changed (so the half-second held() check stays cheap)."""
    from . import wisdom_db
    base = wisdom_db.db_path(home)
    sig = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(str(base) + suffix)
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    key = (_head(c), tuple(sig))  # the head AND the database file: a change anywhere in the log is seen
    with _lock:
        hit = _chain_cache.get(str(home))
    if hit and hit[0] == key and key[0] is not None:
        return hit[1]
    ok = _chain_ok(c)
    with _lock:
        _chain_cache[str(home)] = (key, ok)
    return ok


def _chain_ok(c) -> bool:
    """The kept part of the log links up and ends at the head. The head and the log are read in ONE read transaction, so a commit between
    the two reads (WAL) cannot make the log look longer than the head."""
    began = False
    try:
        try:
            c.execute("BEGIN")
            began = True
        except sqlite3.Error:
            pass  # the caller already has a transaction open: it is the snapshot
        head = _head(c)
        rows = c.execute("SELECT counter, kind, key, hash, val, prev, mac FROM tw_log ORDER BY counter").fetchall()
    except sqlite3.Error:
        return False
    finally:
        if began:
            try:
                c.execute("COMMIT")
            except sqlite3.Error:
                pass
    if head is None:
        return not rows
    last = None
    for r in rows:
        if last is not None and (r[0] <= last[0] or r[5] != last[6]):
            return False
        if not hmac.compare_digest(str(r[6]), _chain_mac(r[5], r[0], r[1], r[2], r[3], r[4])):
            return False
        last = r
    return last is not None and last[0] == head[0] and hmac.compare_digest(str(last[6]), head[1])


# ---- what each kind looks like now -----------------------------------------------------------------------------------------
Snap = dict  # {key: (hash, val or None)}


def _snap_lessons(home, c) -> Snap:
    out: Snap = {}
    try:
        rows = c.execute("SELECT id, problem, fix, error, scope, trig, software, version, status, approval, pinned FROM lessons").fetchall()
    except sqlite3.Error:
        return out
    for r in rows:
        out[str(r[0])] = (_sha("lesson", *tuple(r)), None)
    return out


def _snap_settings(home, c) -> Snap:
    out: Snap = {}
    for k in SETTING_KEYS:
        try:
            r = c.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
        except sqlite3.Error:
            r = None
        if r is not None:
            out[k] = (_sha("setting", k, r[0]), str(r[0]))
    return out


_quick: dict[str, tuple[tuple, str]] = {}


def _folder_sig(path: Path) -> tuple:
    sig = []
    try:
        for root, dirs, files in os.walk(path):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(root, f)
                try:
                    st = os.lstat(p)
                    sig.append((p, st.st_size, st.st_mtime_ns))
                except OSError:
                    sig.append((p, -1, 0))
            for d in dirs:
                sig.append((os.path.join(root, d), 0, 0))
    except OSError:
        pass
    return tuple(sig)


def _skill_folder_hash(path: Path) -> str:
    from .skills import folder_hash
    if not path.is_dir():
        return ""
    sig = _folder_sig(path)
    hit = _quick.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    h = folder_hash(path)
    _quick[str(path)] = (sig, h)
    return h


def _snap_skills(home, c) -> Snap:
    out: Snap = {}
    try:
        rows = c.execute("SELECT name, status, approval, content_hash, has_code, scope, description, tags, source, trust, pinned FROM skills").fetchall()
    except sqlite3.Error:
        return out
    root = Path(home) / "lessons" / "skills"
    for r in rows:
        folder = root / r[0]
        archived = r[1] in ("archived", "retired")
        disk = "" if archived else _skill_folder_hash(folder)
        out[str(r[0])] = (_sha("skill", *tuple(r), disk), None)
    return out


def _memory_con(home):
    from . import memory_db
    p = memory_db.db_path(home)
    if not p.exists():
        return None
    c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=5.0)
    return c


_file_sha: dict[str, tuple[tuple, str]] = {}


def _picture_file_hash(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return "missing"
    sig = (st.st_size, st.st_mtime_ns)
    hit = _file_sha.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return "unreadable"
    _file_sha[str(path)] = (sig, h.hexdigest())
    return h.hexdigest()


def _snap_memory(home, kinds) -> dict[str, Snap]:
    out: dict[str, Snap] = {k: {} for k in kinds}
    c = _memory_con(home)
    if c is None:
        return out
    try:
        if "fact" in kinds:
            try:
                for r in c.execute("SELECT id, text, scope, source, confirmed, pinned FROM facts"):
                    out["fact"][str(r[0])] = (_sha("fact", *r), None)
            except sqlite3.Error:
                pass
        if "picture" in kinds:
            try:
                from . import memory_pictures
                base = memory_pictures.pictures_dir(home)
                for r in c.execute("SELECT id, name, kind, description, scope, source, file, pinned FROM pictures"):
                    out["picture"][str(r[0])] = (_sha("picture", *r, _picture_file_hash(base / str(r[6]))), None)  # pinned is in r
            except sqlite3.Error:
                pass
        if "camera" in kinds:
            try:
                for r in c.execute("SELECT name, folder FROM cameras"):
                    out["camera"][str(r[0])] = (_sha("camera", *r), None)
            except sqlite3.Error:
                pass
    finally:
        c.close()
    return out


def _snap_remote(home) -> Snap:
    from .remote import store as rs
    out: Snap = {}
    raw = rs._raw_settings(Path(home))
    for k in ("allow_remote_enable", "allow_remote_wisdom"):
        v = "1" if raw.get(k) is True else "0"
        out[k] = (_sha("remote", k, v), v)
    return out


def _snap_machines(home) -> Snap:
    out: Snap = {}
    try:
        raw = json.loads(Path(rs_hosts_path(home)).read_text(encoding="utf-8"))
        hosts = raw.get("hosts") if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return out
    if not isinstance(hosts, dict):  # a malformed file (a list, say) has no machines; it must not break the check
        return out
    for name, item in hosts.items():
        if isinstance(item, dict) and item.get("enabled") is True:
            # every field counts (confirm, access, roots, reboot_allowed, account, key_path, the pin...): any of them can widen access
            out[str(name)] = (_sha("machine", name, json.dumps(item, sort_keys=True, default=str)), "1")
    return out


def desktop_file(home) -> Path:
    return Path(home) / "desktop.json"


def _snap_desktop(home) -> Snap:
    """Build 69 (D4): the computer-control settings file (<home>/desktop.json: stop key, action limit, "ask once per program", the person's
    private-window list). One item, "settings", present only while the file exists (a 1.12.3 home has none)."""
    try:
        p = desktop_file(home)
        if not p.is_file():
            return {}
        return {"settings": (_sha("desktop", "settings", hashlib.sha256(p.read_bytes()).hexdigest()), "1")}
    except OSError:
        return {"settings": (_sha("desktop", "settings", "unreadable"), "1")}


def rs_hosts_path(home) -> Path:
    from .remote import store as rs
    return rs.hosts_path(Path(home))


def model_hash(entry) -> str:
    """The hash of a model entry's `own_hardware` binding (an entry or a plain dict)."""
    g = (lambda k, d="": entry.get(k, d)) if isinstance(entry, dict) else (lambda k, d="": getattr(entry, k, d))
    base = str(g("base_url") or "").strip().rstrip("/")
    return _sha("model", g("name"), bool(g("own_hardware", False)), g("own_hardware_for"), g("own_hardware_fp"), base,
                str(g("protocol") or "openai"))


_registry_hint: dict[str, Path] = {}


def use_registry(home, path) -> None:
    """The app tells where its models file is (it may be given on the command line). When the ledger was made before the file was
    known, the flags in it at that first look are recorded as Trigami's own (trust on first use, once)."""
    new = str(home) not in _registry_hint or _registry_hint[str(home)] != Path(path)
    _registry_hint[str(home)] = Path(path)
    if not new or not _has_db(home):
        return
    try:
        c = _connect(home)
        try:
            _ensure_tables(c)
            db_id = _db_id(c)
            if not _models_pending(c, db_id):
                return
            c.execute("BEGIN IMMEDIATE")
            try:
                for key, (h, val) in _snap_models(home).items():
                    _append(c, db_id, "model", key, h, val)
                _append(c, db_id, "meta", "models_pending", "", None)  # a chained record, so it cannot be re-armed without the key
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            mirror(home, c)
        finally:
            c.close()
        _clear(home)
    except Exception:
        pass


def _models_pending(c, db_id: str) -> bool:
    """True while the ledger says (in a MAC-checked record, with an intact chain) that the models file was not known at the first
    baseline. An unsigned flag in the database cannot turn this on."""
    return "models_pending" in _states(c, db_id, ("meta",)).get("meta", {}) and _chain_ok(c)


def _registry_paths(home) -> list[Path]:
    out = [_registry_hint[str(home)]] if str(home) in _registry_hint else []
    out += [Path(home) / "models.toml", Path(home) / "models.json"]
    if os.environ.get("TRIGAMI_MODELS"):
        out.append(Path(os.environ["TRIGAMI_MODELS"]))
    return out


def _snap_models(home) -> Snap:
    out: Snap = {}
    from .ui.store import read_raw_registry
    for p in _registry_paths(home):
        if not p.is_file():
            continue
        try:
            raw = read_raw_registry(p)
        except Exception:
            continue
        for name, e in (raw.get("models") or {}).items():
            if isinstance(e, dict) and e.get("own_hardware") is True:
                out[str(name)] = (model_hash({"name": name, **e}), "1")
        break
    return out


def _snapshot(home, kinds, c=None) -> dict[str, Snap]:
    """The current hash (and value, for settings) of every protected item of these kinds. `c` is an open wisdom connection."""
    out: dict[str, Snap] = {}
    own = c is None
    if own and any(k in kinds for k in ("lesson", "skill", "setting")):
        c = _connect(home)
    try:
        if "lesson" in kinds:
            out["lesson"] = _snap_lessons(home, c)
        if "skill" in kinds:
            out["skill"] = _snap_skills(home, c)
        if "setting" in kinds:
            out["setting"] = _snap_settings(home, c)
    finally:
        if own and c is not None:
            c.close()
    mem = [k for k in ("fact", "picture", "camera") if k in kinds]
    if mem:
        out.update(_snap_memory(home, mem))
    if "remote" in kinds:
        out["remote"] = _snap_remote(home)
    if "machine" in kinds:
        out["machine"] = _snap_machines(home)
    if "model" in kinds:
        out["model"] = _snap_models(home)
    if "desktop" in kinds:
        out["desktop"] = _snap_desktop(home)
    return out


# ---- the ledger's life -----------------------------------------------------------------------------------------------------
def _versions(c) -> dict:
    """Counters that only a Trigami version writing to the database moves forward (history rows); used to tell that an older version ran."""
    v = {}
    for name, q in (("changes", "SELECT COALESCE(MAX(id),0) FROM changes"), ("skill_changes", "SELECT COALESCE(MAX(id),0) FROM skill_changes"),
                    ("runs", "SELECT COUNT(*) FROM runs"),
                    ("lesson_ts", "SELECT COALESCE(MAX(MAX(created), MAX(updated)),0) FROM lessons"),
                    ("skill_ts", "SELECT COALESCE(MAX(MAX(created), MAX(updated)),0) FROM skills")):
        try:
            v[name] = float(c.execute(q).fetchone()[0])
        except sqlite3.Error:
            v[name] = 0.0
    return v


def _remember_versions(c) -> None:
    _meta_set(c, "seen", json.dumps(_versions(c)))


def _baseline(home, c, db_id: str, kinds=KINDS) -> int:
    """Record the present state of everything as Trigami's own (first use, or the user trusting a restore)."""
    snaps = _snapshot(home, kinds, c)
    n = 0
    for kind, snap in snaps.items():
        for key, (h, val) in snap.items():
            _append(c, db_id, kind, key, h, val)
            n += 1
    if n == 0:
        _append(c, db_id, "meta", "baseline", _sha("baseline"), None)
    if "model" in kinds and not any(p.is_file() for p in _registry_paths(home)):
        # the models file is not known yet (the app tells it later): its flags are trusted once, when it does (a chained record)
        _append(c, db_id, "meta", "models_pending", _sha("pending"), None)
    _meta_set(c, "format", str(FORMAT))
    _remember_versions(c)
    return n


_COLUMNS = {"tw_log": {"counter", "kind", "key", "hash", "val", "at", "prev", "mac"},
            "tw_state": {"kind", "key", "hash", "val", "counter", "mac"}, "tw_head": {"id", "counter", "mac"}, "tw_meta": {"key", "value"}}


def _repair_tables(c) -> None:
    """Drop a ledger table whose shape is wrong (somebody replaced it); the user's trust in the restore question then rebuilds it."""
    for name, cols in _COLUMNS.items():
        try:
            have = {r[1] for r in c.execute(f"PRAGMA table_info({name})")}
        except sqlite3.Error:
            have = set()
        if have and have != cols:
            c.execute(f"DROP TABLE {name}")


def _has_state(c) -> bool:
    try:
        return c.execute("SELECT 1 FROM tw_state LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return False


def _ensure(home, c, in_txn: bool = False) -> tuple[str, bool]:
    """Make sure the ledger exists (silent baseline on first use). Returns (db_id, usable).
    The ledger is the MAC-checked `tw_state` rows; the head only drives the restore question. A database with NO such rows but with
    a head, log rows or a secret-store head was wiped or restored: not usable, so everything is held until the user trusts it."""
    _ensure_tables(c)
    db_id = _db_id(c)
    if _has_state(c):
        return db_id, True
    sh = _store_head(home)
    try:
        had_log = c.execute("SELECT 1 FROM tw_log LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        had_log = False
    if _head(c) is not None or had_log or (sh is not None and sh[0] > 0):
        return db_id, False
    if in_txn:
        _baseline(home, c, db_id)
    else:
        c.execute("BEGIN IMMEDIATE")
        try:
            if not _has_state(c):
                _baseline(home, c, db_id)
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        mirror(home, c)
    _clear(home)
    return db_id, True


def _clear(home=None) -> None:
    with _lock:
        if home is None:
            _cache.clear()
        else:
            for k in [k for k in _cache if k[0] == str(home)]:
                _cache.pop(k, None)


_user = threading.local()


def user_ok(kind: str, key: str) -> None:
    """Called inside a store's transaction by the user's own explicit approval of this item (their Approve on the Wisdom or Skills
    screen, or the tap on the phone): this write is blessed even when the item was flagged before. Never for an automatic approval."""
    s = getattr(_user, "keys", None)
    if s is None:
        s = _user.keys = set()
    s.add((kind, key))


class Token:
    def __init__(self, home, kinds, c, db_id, expected, before):
        self.home, self.kinds, self.c, self.db_id, self.expected, self.before = home, kinds, c, db_id, expected, before
        self.head: tuple[int, str] | None = None


def begin(home, kinds, c=None) -> Token | None:
    """Take the snapshot before a Trigami write, under the store's own lock. `c` is the wisdom connection when the caller is inside
    its transaction (lessons, settings, skills). Never raises."""
    _user.keys = set()  # nothing the user meant carries over from an earlier (failed) write
    try:
        kinds = tuple(kinds)
        if c is None and not _has_db(home):
            return None
        opened = c is None
        cc = c if c is not None else _connect(home)
        try:
            db_id, usable = _ensure(home, cc, in_txn=not opened)
            if not usable:
                return None
            expected = _states(cc, db_id, kinds)
            before = _snapshot(home, kinds, cc)
        finally:
            if opened:
                cc.close()
        return Token(home, kinds, c, db_id, expected, before)
    except Exception:
        return None


def finish(tok: Token | None, c=None) -> None:
    """Record what changed during the write (inside the same transaction when `c` is the caller's connection)."""
    if tok is None:
        return
    try:
        opened = c is None
        cc = c if c is not None else _connect(tok.home)
        try:
            if opened:
                cc.execute("BEGIN IMMEDIATE")
            try:
                after = _snapshot(tok.home, tok.kinds, cc)
                meant = getattr(_user, "keys", None) or set()
                _user.keys = set()
                head = None
                for kind in tok.kinds:
                    exp, bef, aft = tok.expected.get(kind, {}), tok.before.get(kind, {}), after.get(kind, {})
                    for key, (h, val) in aft.items():
                        flagged_before = key in bef and (key not in exp or exp[key][0] != bef[key][0])
                        if flagged_before and (kind, key) not in meant:
                            continue  # already differed from the ledger: only the user's Approve or Delete clears it, never a later write
                        if key in bef and not flagged_before and bef[key][0] == h:
                            continue  # matched before, unchanged
                        if key in exp and exp[key][0] == h:
                            continue
                        head = _append(cc, tok.db_id, kind, key, h, val)
                    for key in (set(exp) & set(bef)) - set(aft):  # Trigami deleted it in this write: drop the record (an outside deletion keeps it)
                        head = _append(cc, tok.db_id, kind, key, "", None)
                _remember_versions(cc)
                if head is not None:
                    _prune(cc, tok.db_id)
                if opened:
                    cc.execute("COMMIT")
            except BaseException:
                if opened:
                    try:
                        cc.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            tok.head = head
        finally:
            if opened:
                cc.close()
    except Exception:
        pass
    _clear(tok.home)


def mirror(tok_or_home, c=None) -> None:
    """Copy the head to the secret store (after the database commit). Never raises."""
    try:
        home = tok_or_home.home if isinstance(tok_or_home, Token) else tok_or_home
        cc = c if c is not None else _connect(home)
        try:
            h = _head(cc)
        finally:
            if c is None:
                cc.close()
        if h:
            _mirror(home, *h)
    except Exception:
        pass


@contextlib.contextmanager
def writing(home, kinds):
    """For stores that are not in `wisdom.sqlite3` (Memory, saved pictures, cameras, the remote files): around one Trigami write."""
    tok = begin(home, kinds)
    try:
        yield tok
    finally:
        if tok is not None:
            finish(tok)
            mirror(tok)


def bless(home, kind: str, key: str, h: str, val: str | None = None) -> None:
    """An explicit record: Trigami itself, on the user's say-so, set this item (for example a model's own_hardware flag)."""
    try:
        c = _connect(home)
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                db_id, usable = _ensure(home, c, in_txn=True)
                if usable:
                    _append(c, db_id, kind, key, h, val)
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            mirror(home, c)
        finally:
            c.close()
    except Exception:
        pass
    _clear(home)


# ---- the check -------------------------------------------------------------------------------------------------------------
def _older_ran(c) -> bool:
    try:
        seen = json.loads(_meta_get(c, "seen", "{}") or "{}")
    except ValueError:
        return False
    if not seen:
        return False
    now = _versions(c)
    if any(float(now.get(k, 0)) > float(seen.get(k, 0)) for k in now):
        return True
    # a protected setting an older version wrote: its old MAC verifies, its new one does not
    try:
        from .wisdom import _setting_mac, read_signed
        from .wisdom_db import get_meta
        for key in SETTING_KEYS:
            v, m = get_meta(c, key), get_meta(c, key + "_mac")
            if v is not None and m is not None and hmac.compare_digest(str(m), _setting_mac(key, v)) and read_signed(c, key, False)[1]:
                return True
    except Exception:
        pass
    return False


def _restore_pending(home, c) -> bool:
    if _meta_get(c, "trusted_restore") == "1":
        pass
    h, sh = _head(c), _store_head(home)
    if sh is None:
        return False
    if h is None:
        return True
    return h[0] < sh[0]


def scan(home) -> dict:
    """The full check, wrapped: an unreadable or tampered ledger gives {"ledger": "broken", "restore": True, "unreadable": True} instead of an error."""
    try:
        return _scan(home)
    except Exception:
        return {"items": [], "restore": True, "older": False, "ledger": "broken", "unreadable": True, "store": store_is_real(), "format": FORMAT}


def _scan(home) -> dict:
    """The full check. Returns {"items": [...], "restore": bool, "older": bool, "ledger": "ok"|"broken"|"none", "store": bool}.
    Each item: {id, kind, key, hash, why: "new"|"changed"|"removed", group: "older"|""}."""
    out = {"items": [], "restore": False, "older": False, "ledger": "none", "store": store_is_real(), "format": FORMAT}
    try:
        if not _has_db(home):
            return out
        c = _connect(home)
    except Exception:
        return out
    try:
        db_id, usable = _ensure(home, c)
        if not usable:
            out["restore"] = True
            return out
        out["ledger"] = "ok" if _chain_ok(c) else "broken"
        out["restore"] = _restore_pending(home, c)
        exp = _states(c, db_id)
        snaps = _snapshot(home, KINDS, c)
        older = _older_ran(c)
        out["older"] = older
        for kind, snap in snaps.items():
            for key, (h, _val) in snap.items():
                e = exp.get(kind, {}).get(key)
                if e is not None and e[0] == h:
                    continue
                item = {"id": f"{kind}:{key}", "kind": kind, "key": key, "hash": h, "why": "changed" if e else "new", "group": ""}
                if older and _plausible_older(home, c, kind, key):
                    item["group"] = "older"
                out["items"].append(item)
        for key, e in exp.get("setting", {}).items():  # a protected setting that was deleted reads as its blessed value
            if key not in snaps.get("setting", {}):
                out["items"].append({"id": f"setting:{key}", "kind": "setting", "key": key, "hash": "", "why": "removed", "group": ""})
        return out
    finally:
        c.close()


def _plausible_older(home, c, kind: str, key: str) -> bool:
    """Could an older Trigami version (no tripwire) have made this change in the ordinary way? The same classification only changes how
    many questions are asked: the item is held back either way."""
    try:
        try:
            seen = json.loads(_meta_get(c, "seen", "{}") or "{}")
        except ValueError:
            seen = {}
        if kind == "lesson":
            from .wisdom import _to_dict, is_verified
            r = c.execute("SELECT *, MAX(created, updated) AS newest FROM lessons WHERE id=?", (key,)).fetchone()
            x = _to_dict(r) if r else None
            # the row is newer than anything this version ever wrote, and it is ordinary: pending, or verified with a signature that checks
            return (bool(x) and float(r["newest"]) > float(seen.get("lesson_ts", 0))
                    and (x.get("status") not in ("verified", "approved") or is_verified(x)))
        if kind == "skill":
            r = c.execute("SELECT status, approval, MAX(created, updated) FROM skills WHERE name=?", (key,)).fetchone()
            return bool(r) and float(r[2]) > float(seen.get("skill_ts", 0)) and (r[0] != "verified" or bool(r[1]))
        if kind == "setting":
            from .wisdom import _setting_mac
            v = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            m = c.execute("SELECT value FROM meta WHERE key=?", (key + "_mac",)).fetchone()
            return bool(v and m) and hmac.compare_digest(str(m[0]), _setting_mac(key, v[0]))
    except Exception:
        return False
    return False


def held(home, kind: str) -> dict[str, str]:
    """{key: why} of the items of this kind that were changed, added or (for a setting) removed outside Trigami; the key HOLD_ALL
    means everything of the kind. Cheap: a cached answer for half a second. Never raises. An error while checking a setting, a remote
    switch, a model flag or a machine, and (build 67 review) any error in the check itself, holds ALL of that kind (fails toward
    holding) and the notice says the ledger could not be read."""
    k = (str(home), kind)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(k)
        if hit and now - hit[0] < RECHECK_S:
            return hit[1]
    res = _Held()
    try:
        if not _has_db(home):
            return res
        c = _connect(home)
        try:
            db_id, usable = _ensure(home, c)
            snap = _snapshot(home, (kind,), c)[kind]
            if not usable:  # wiped or restored: hold everything until the user trusts it
                res = _Held({key: "restore" for key in snap})
                res[HOLD_ALL] = "restore"
            elif _restore_pending(home, c) or not _chain_ok_cached(home, c):
                # the head is behind the secret store's, or the log does not hold together: nothing is trusted until the user answers
                res = _Held({key: "restore" for key in snap})
                res[HOLD_ALL] = "broken"
            else:
                exp = _states(c, db_id, (kind,)).get(kind, {})
                for key, (h, _v) in snap.items():
                    e = exp.get(key)
                    if e is None or e[0] != h:
                        res[key] = "changed" if e else "new"
                if kind == "setting":
                    for key in exp:
                        if key not in snap:
                            res[key] = "removed"
        finally:
            c.close()
    except Exception:
        res = _Held({HOLD_ALL: "error"})  # the record cannot be read: hold everything of every kind (the user's own lessons come back
        # when they trust it again from this computer's screen)
    with _lock:
        _cache[k] = (now, res)
    return res


def has_record(home, kind: str, key: str) -> bool:
    """True when the ledger has a MAC-checked record for this item (used so a deleted setting is not mistaken for a never-set one)."""
    try:
        if not _has_db(home):
            return False
        c = _connect(home)
        try:
            return key in _states(c, _db_id(c), (kind,)).get(kind, {})
        finally:
            c.close()
    except Exception:
        return False


def blessed_value(home, kind: str, key: str):
    """The value the ledger last recorded for an item (settings and switches keep one), or None."""
    try:
        c = _connect(home)
        try:
            e = _states(c, _db_id(c), (kind,)).get(kind, {}).get(key)
        finally:
            c.close()
        return e[1] if e else None
    except Exception:
        return None


def setting_value(home, key: str, stored):
    """What a protected setting reads as: the stored value when it is Trigami's own, else the last blessed value, else the safe
    default. Never looser than what the user last chose."""
    try:
        h = held(home, "setting")
        if key not in h and HOLD_ALL not in h:
            return stored
        v = blessed_value(home, "setting", key)
        if v is not None:
            return v
    except Exception:
        pass
    safe = SETTING_DEFAULT.get(key, "off")
    if key == "auto_approve" and stored in SETTING_RANK:
        return stored if SETTING_RANK[stored] <= SETTING_RANK["safe"] else "safe"
    return safe


def remote_flag(home, key: str, stored: bool) -> bool:
    """A remote setting reads as off while it is held (unless the last blessed value was on, which it then keeps)."""
    try:
        h = held(home, "remote")
        if key not in h and HOLD_ALL not in h:
            return stored
        return blessed_value(home, "remote", key) == "1" and HOLD_ALL not in h
    except Exception:
        return False


def model_held(home, entry) -> bool:
    """True when this model entry claims own_hardware but Trigami has no record of that claim, or the record differs."""
    try:
        if not getattr(entry, "own_hardware", False):
            return False
        name = str(getattr(entry, "name", ""))
        h = held(home, "model")
        if name in h or HOLD_ALL in h:
            return True
        have = _state_hash(home, "model", name)
        return not have or have != model_hash(entry)
    except Exception:
        return True


def _state_hash(home, kind: str, key: str) -> str:
    if not _has_db(home):
        return ""
    c = _connect(home)
    try:
        e = _states(c, _db_id(c), (kind,)).get(kind, {}).get(key)
        return e[0] if e else ""
    finally:
        c.close()


# ---- the questions -----------------------------------------------------------------------------------------------------------
def notice(home) -> dict:
    """What the Wisdom screen and the banner show. Every item carries the hash of what it is NOW; Approve and Delete name that hash
    and act only if the item still has it (like Wisdom.approve(expect_hash))."""
    r = scan(home)

    def row(i):
        return dict(i, local_only=_local_only(home, i), text=describe(home, i))
    items = [row(i) for i in r["items"] if not i["group"]]
    grouped = [row(i) for i in r["items"] if i["group"]]
    return {"items": items, "older": grouped, "restore": bool(r["restore"]), "ledger": r["ledger"], "store": bool(r["store"]),
            "unreadable": bool(r.get("unreadable")), "format": r.get("format", FORMAT),
            "count": len(r["items"]) + (1 if r["restore"] else 0)}


def describe(home, item: dict) -> str:
    """A plain description of what the item is now (never a secret). It is what the user reads before pressing Approve."""
    kind, key = item["kind"], item["key"]
    try:
        if kind == "lesson":
            r = _connect(home)
            try:
                x = r.execute("SELECT problem, fix, status, scope FROM lessons WHERE id=?", (key,)).fetchone()
            finally:
                r.close()
            return f"Lesson ({x[2]}, for {x[3]}): {str(x[0])[:200]} -> {str(x[1])[:200]}" if x else f"Lesson {key}"
        if kind == "skill":
            r = _connect(home)
            try:
                x = r.execute("SELECT description, status, tags FROM skills WHERE name=?", (key,)).fetchone()
            finally:
                r.close()
            files = []
            folder = Path(home) / "lessons" / "skills" / key
            if folder.is_dir():
                for root, _d, fs in os.walk(folder):
                    for f in sorted(fs):
                        files.append(os.path.relpath(os.path.join(root, f), folder).replace("\\", "/"))
            more = ""
            if len(files) > 12:
                more, files = f" (and {len(files) - 12} more)", files[:12]
            return (f"Skill {key} ({x[1]}): {str(x[0])[:200]}; files: {', '.join(files) or 'none'}{more}" if x else f"Skill {key}")
        if kind == "fact":
            c = _memory_con(home)
            try:
                x = c.execute("SELECT text, scope FROM facts WHERE id=?", (key,)).fetchone() if c else None
            finally:
                if c:
                    c.close()
            return f"Memory note ({x[1]}): {str(x[0])[:300]}" if x else f"Memory note {key}"
        if kind == "picture":
            c = _memory_con(home)
            try:
                x = c.execute("SELECT name, kind, description, source FROM pictures WHERE id=?", (key,)).fetchone() if c else None
            finally:
                if c:
                    c.close()
            return (f"Reference picture \"{str(x[0])[:80]}\" ({x[1]}, from {x[3]}): {str(x[2])[:200] or 'no description'}" if x
                    else f"Reference picture {key}")
        if kind == "camera":
            c = _memory_con(home)
            try:
                x = c.execute("SELECT folder FROM cameras WHERE name=?", (key,)).fetchone() if c else None
            finally:
                if c:
                    c.close()
            return f"Trusted camera \"{key}\" reads pictures from the folder {str(x[0])[:200]}" if x else f"Trusted camera {key}"
        if kind == "setting":
            what = {"auto_approve": "The setting \"Let Trigami approve its own lessons\"",
                    "skill_draft_mode": "The setting \"Draft skills after multi-step tasks\"",
                    "enabled": "The switch that turns Wisdom on or off", "self_review": "The setting for the after-task self-review",
                    "trust_home_network": "The setting \"Trust devices on my home network\"",
                    "vault_enabled": "The setting \"Saved logins\"",
                    "vault_ext": "The setting \"Use saved logins in my own browser (through the Trigami extension)\"",
                    "vault_visible": "The setting \"Use saved logins in a visible Trigami browser window\"",
                    "vault_unattended": "The setting \"Use saved logins when nobody is watching (scheduled runs, worker mode, job loops)\"",
                    "vault_braveheart": "The setting \"Use saved logins in Braveheart runs\"",
                    "desktop_control": "The switch \"Let the assistant use my computer\"",
                    "graph_config_digest": "The saved Microsoft 365 settings (their signature)",
                    "office_braveheart_mode": "The setting \"Office files under Braveheart\"",
                    "office_trusted_folders": "The list \"Open with Office without asking\" (folders whose Word, Excel and PowerPoint files open without a question)"}.get(key, f"Setting {key}")
            c = _connect(home)
            try:
                v = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            finally:
                c.close()
            return f"{what}: now {str(v[0])[:20]}" if v else f"{what}: it was removed (it reads as {blessed_value(home, 'setting', key)})"
        if kind == "remote":
            return {"allow_remote_enable": "The setting that lets other devices turn machines on",
                    "allow_remote_wisdom": "The setting that lets other devices approve lessons"}.get(key, f"Setting {key}") + ": now on"
        if kind == "desktop":
            return "The computer-control settings file (desktop.json) was changed outside Trigami"
        if kind == "machine":
            return f"Machine turned on: {key}"
        if kind == "model":
            return f"Model {key} marked as running on your own hardware"
    except Exception:
        pass
    return f"{kind} {key}"


def _local_only(home, item: dict) -> bool:
    if item["kind"] in LOCAL_ONLY_KINDS:
        return True
    try:
        if item["kind"] == "skill":
            from .skills import has_code
            folder = Path(home) / "lessons" / "skills" / item["key"]
            if not folder.is_dir():
                return True
            return bool(has_code(folder)[0])  # decided from the files on disk, never from the database column
        if item["kind"] == "lesson":
            from .wisdom import _COMMANDISH, _SCRIPTFILE
            c = _connect(home)
            try:
                r = c.execute("SELECT problem, fix FROM lessons WHERE id=?", (item["key"],)).fetchone()
            finally:
                c.close()
            return True if r is None else bool(_COMMANDISH.search(f"{r[0]} {r[1]}") or _SCRIPTFILE.search(f"{r[0]} {r[1]}"))
    except Exception:
        return True
    return False


def find(home, item_id: str) -> dict | None:
    for i in scan(home)["items"]:
        if i["id"] == item_id:
            return i
    return None


def _forget_caches() -> None:
    try:
        from . import wisdom
        wisdom._OK_CACHE.clear()  # a lesson's cached "usable" answer must not outlive the user's Approve
    except Exception:
        pass


_LOOSE = {"auto_approve": {"off": 0, "safe": 1, "all": 2}, "skill_draft_mode": {"off": 0, "ask": 0, "on": 1}, "enabled": {"0": 0, "1": 1},
          "self_review": {"0": 0, "1": 1}, "trust_home_network": {"0": 0, "1": 1}, "vault_enabled": {"0": 0, "1": 1}, "vault_ext": {"0": 0, "1": 1}, "vault_visible": {"0": 0, "1": 1}, "vault_unattended": {"0": 0, "1": 1}, "vault_braveheart": {"0": 0, "1": 1}, "desktop_control": {"0": 0, "1": 1}, "allow_remote_enable": {"0": 0, "1": 1}, "allow_remote_wisdom": {"0": 0, "1": 1},
          "office_braveheart_mode": {"ask": 0, "scan_pass": 1, "open_all": 2}}


def looser(key: str, new, blessed) -> bool:
    """True when `new` grants more than `blessed` (or than the safe default when nothing was blessed). Unknown values count as looser."""
    if key == "office_trusted_folders":  # any other list than the one the user last saved is a change nobody chose (only the empty list is not looser)
        return new != "[]" and new != blessed
    if key == "graph_config_digest":  # a signature has no order: any other value than the one the user last saved is a change nobody chose
        return new != blessed
    order = _LOOSE.get(key)
    if order is None:
        return False
    base = blessed if blessed is not None else SETTING_DEFAULT.get(key, "0" if key.startswith("allow_") else "off")
    if new not in order or base not in order:
        return True
    return order[new] > order[base]


def approve(home, item_id: str, expect_hash: str | None = None, *, grouped: bool = False) -> bool:
    """Trust this item as it is now: write a ledger record for it. With `expect_hash` the item must still be exactly what was shown.
    This is not an approval of a lesson or a skill (those keep their own signature and their own screen); it only says the change
    was meant. A protected setting that an older version changed (its old MAC verifies) is signed again, so it reads as set."""
    i = find(home, item_id)
    if i is None:
        return False
    if i["why"] == "removed":
        v = blessed_value(home, "setting", i["key"])
        _reset_setting(home, i["key"], v if v is not None else SETTING_DEFAULT.get(i["key"], "off"))
        _forget_caches()
        return True
    if expect_hash is not None and i.get("hash") != expect_hash:
        return False
    snap = _snapshot(home, (i["kind"],))[i["kind"]]
    if i["key"] not in snap or snap[i["key"]][0] != i["hash"]:
        return False
    h, val = snap[i["key"]]
    if grouped and i["kind"] in ("setting", "remote", "model", "machine"):
        # the one answer to the older-version question never grants more than the user had chosen: that needs its own Approve here
        if i["kind"] in ("model", "machine") or looser(i["key"], val, blessed_value(home, i["kind"], i["key"])):
            return False
    if i["kind"] == "setting" and val is not None:
        try:
            c = _connect(home)
            try:
                older = _plausible_older(home, c, "setting", i["key"])
            finally:
                c.close()
            if older:
                _reset_setting(home, i["key"], val)  # signs it again (and blesses it through the store's own write path)
                _forget_caches()
                return True
        except Exception:
            pass
    bless(home, i["kind"], i["key"], h, val)
    _forget_caches()
    return True


def approve_group(home, pairs: list | None = None) -> int:
    """Trust the items of the older-version question. `pairs` is [(id, hash)] of what was shown; an item that no longer has that
    hash (or was not shown) is left alone. With no pairs given, nothing is approved."""
    n = 0
    want = {str(a): str(b) for a, b in (pairs or [])}
    for i in scan(home)["items"]:
        if i["group"] == "older" and i["id"] in want and approve(home, i["id"], want[i["id"]], grouped=True):
            n += 1
    return n


def delete(home, item_id: str, expect_hash: str | None = None) -> bool:
    """Remove the item (or, for a setting, put back its last blessed value) through the store's own write path, which blesses it.
    With `expect_hash` the item must still be exactly what was shown."""
    i = find(home, item_id)
    if i is None:
        return False
    if expect_hash is not None and i.get("hash") != expect_hash and i["why"] != "removed":
        return False
    kind, key = i["kind"], i["key"]
    _forget_caches()
    try:
        if kind == "lesson":
            from .wisdom import Wisdom
            return bool(Wisdom(home).delete(key))
        if kind == "skill":
            from .skills import SkillStore
            return bool(SkillStore(home).delete(key)[0])
        if kind == "fact":
            from . import memory_db
            with memory_db._open(home) as con, memory_db._write_lock(home):
                con.execute("DELETE FROM facts WHERE id=?", (key,))
            return True
        if kind == "picture":
            from . import memory_pictures
            return bool(memory_pictures.delete_picture(home, key))
        if kind == "camera":
            from . import memory_pictures
            return bool(memory_pictures.remove_camera(home, key))
        if kind == "setting":
            val = blessed_value(home, "setting", key)
            _reset_setting(home, key, val if val is not None else SETTING_DEFAULT.get(key, "off"))
            return True
        if kind == "remote":
            from .remote import store as rs
            if key == "allow_remote_enable":
                rs.write_settings(Path(home), False)
            else:
                rs.write_wisdom_setting(Path(home), False)
            return True
        if kind == "desktop":
            with writing(home, ("desktop",)):
                user_ok("desktop", "settings")
                desktop_file(home).unlink(missing_ok=True)  # the settings fall back to their defaults
            return True
        if kind == "machine":
            from .remote.store import HostStore
            HostStore(Path(home)).set_enabled(key, False)
            return True
        if kind == "model":
            return _clear_model_flag(home, key)
    except Exception:
        return False
    return False


def _reset_setting(home, key: str, val: str) -> None:
    from .wisdom import Wisdom
    w = Wisdom(home)
    with w._txn() as c:
        w._put_signed(c, key, val)


def _clear_model_flag(home, name: str) -> bool:
    from .ui.store import read_raw_registry, write_registry
    for p in _registry_paths(home):
        if p.is_file():
            data = read_raw_registry(p)
            e = (data.get("models") or {}).get(name)
            if isinstance(e, dict):
                e["own_hardware"] = False
                for k in ("own_hardware_for", "own_hardware_fp"):
                    e.pop(k, None)
                write_registry(p, data)
                with writing(home, ("model",)):
                    pass
                return True
    return False


def trust_restore(home) -> bool:
    """The user said yes to "This looks restored from a backup. Trust it?": everything as it is now becomes the baseline."""
    try:
        c = _connect(home)
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                _repair_tables(c)
                _ensure_tables(c)
                db_id = _db_id(c)
                old = _head(c)
                sh = _store_head(home)
                # a fresh chain: the old log may be cut, put back or broken, and the user has now said what is here is right
                c.execute("DELETE FROM tw_log")
                c.execute("DELETE FROM tw_head")
                c.execute("DELETE FROM tw_state")
                # one record that jumps the counter past the secret store's head (never a loop of padding records)
                if sh is not None and (old is None or old[0] < sh[0]):
                    _append(c, db_id, "meta", "restore", _sha("restore", time.time()), None, counter=sh[0] + 1)
                _baseline(home, c, db_id)
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            mirror(home, c)
        finally:
            c.close()
        _clear(home)
        _forget_caches()
        return True
    except Exception:
        return False


def start_check(home, *, background: bool = True):
    """The full check on start. In a background thread by default; returns the thread (or the result when not background)."""
    if not background:
        return scan(home)
    t = threading.Thread(target=lambda: scan(home), name="tripwire-start", daemon=True)
    t.start()
    return t
