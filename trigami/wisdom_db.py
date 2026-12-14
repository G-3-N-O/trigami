"""Wisdom's SQLite file (build 64, Wisdom 2): the schema, the safe full-text query builder and the one-time move from the
1.10.2 JSON files (lessons/bank.json and state.json).

`<home>/lessons/wisdom.sqlite3` (with its -wal and -shm files) lives inside `lessons/`, a protected config tree the model's file tools
cannot write even under Braveheart (guard.py CONFIG_TREE_NAMES). Everything here uses the standard
library `sqlite3` only, every query is parameterized, and text from a person or a model is NEVER passed to an FTS5 MATCH raw:
`fts_query` turns any text into quoted terms joined with OR.

Never VACUUM this file: the FTS table is an external-content table keyed by the lessons' implicit rowid, and a VACUUM may
renumber it. (If that ever happens, `INSERT INTO lessons_fts(lessons_fts) VALUES('rebuild')` repairs the index.)
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import runlock

log = logging.getLogger("trigami.wisdom")

DB_NAME = "wisdom.sqlite3"
SCHEMA_VERSION = 2  # 2 (build 64, any model): lessons.model and lessons.engine, shown_log.family, the per-family scores table
MAX_TERMS = 24
MIN_TERM, MAX_TERM = 2, 40

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS lessons(
        id TEXT PRIMARY KEY,
        problem TEXT NOT NULL,
        fix TEXT NOT NULL,
        error TEXT NOT NULL DEFAULT '',
        tags TEXT NOT NULL DEFAULT '',
        scope TEXT NOT NULL,
        trig TEXT NOT NULL DEFAULT '{}',
        software TEXT NOT NULL DEFAULT '',
        version TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL,
        status TEXT NOT NULL,
        verified_by TEXT NOT NULL DEFAULT '',
        approval TEXT NOT NULL DEFAULT '',
        user_edited INTEGER NOT NULL DEFAULT 0,
        pinned INTEGER NOT NULL DEFAULT 0,
        shown INTEGER NOT NULL DEFAULT 0, helped INTEGER NOT NULL DEFAULT 0, unhelped INTEGER NOT NULL DEFAULT 0,
        thumbs_up INTEGER NOT NULL DEFAULT 0, thumbs_down INTEGER NOT NULL DEFAULT 0,
        score REAL NOT NULL DEFAULT 0,
        created REAL NOT NULL, last_used REAL NOT NULL, updated REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS lessons_status ON lessons(status)",
    """CREATE VIRTUAL TABLE IF NOT EXISTS lessons_fts USING fts5(problem, fix, error, tags, software,
        content='lessons', content_rowid='rowid', tokenize='porter unicode61 remove_diacritics 2')""",
    """CREATE TRIGGER IF NOT EXISTS lessons_ai AFTER INSERT ON lessons BEGIN
        INSERT INTO lessons_fts(rowid, problem, fix, error, tags, software)
        VALUES (new.rowid, new.problem, new.fix, new.error, new.tags, new.software);
    END""",
    """CREATE TRIGGER IF NOT EXISTS lessons_ad AFTER DELETE ON lessons BEGIN
        INSERT INTO lessons_fts(lessons_fts, rowid, problem, fix, error, tags, software)
        VALUES ('delete', old.rowid, old.problem, old.fix, old.error, old.tags, old.software);
    END""",
    # only a change to an indexed column touches the index; a counter bump (shown, helped, score) does not
    """CREATE TRIGGER IF NOT EXISTS lessons_au AFTER UPDATE OF problem, fix, error, tags, software ON lessons BEGIN
        INSERT INTO lessons_fts(lessons_fts, rowid, problem, fix, error, tags, software)
        VALUES ('delete', old.rowid, old.problem, old.fix, old.error, old.tags, old.software);
        INSERT INTO lessons_fts(rowid, problem, fix, error, tags, software)
        VALUES (new.rowid, new.problem, new.fix, new.error, new.tags, new.software);
    END""",
    """CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY, project TEXT, started REAL, ended REAL,
        first_try INTEGER, tainted INTEGER NOT NULL DEFAULT 0)""",
    "CREATE TABLE IF NOT EXISTS shown_log(run_id TEXT, lesson_id TEXT, how TEXT, PRIMARY KEY(run_id, lesson_id))",
    """CREATE TABLE IF NOT EXISTS changes(id INTEGER PRIMARY KEY, at REAL, kind TEXT, lesson_id TEXT, before TEXT, after TEXT,
        why TEXT, undone INTEGER NOT NULL DEFAULT 0)""",
)

LESSON_COLUMNS = ("id", "problem", "fix", "error", "tags", "scope", "trig", "software", "version", "source", "status", "verified_by",
                  "approval", "user_edited", "pinned", "shown", "helped", "unhelped", "thumbs_up", "thumbs_down", "score",
                  "created", "last_used", "updated", "model", "engine")  # model and engine exist from schema 2 on (never signed)


def _upgrade(conn: sqlite3.Connection) -> None:
    """Schema 1 -> 2, idempotent: model and engine on lessons ('' for rows learned before), family on shown_log, and the scores
    table (per model family counters). No existing value changes, so every signature stays valid. Two processes at once
    upgrade once (BEGIN IMMEDIATE, then look again)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        have = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if have is None or int(have[0]) < 2:
            for table, col in (("lessons", "model"), ("lessons", "engine"), ("shown_log", "family")):
                if col not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            conn.execute("""CREATE TABLE IF NOT EXISTS scores(lesson_id TEXT NOT NULL, family TEXT NOT NULL, shown INTEGER NOT NULL DEFAULT 0,
                helped INTEGER NOT NULL DEFAULT 0, unhelped INTEGER NOT NULL DEFAULT 0, thumbs_up INTEGER NOT NULL DEFAULT 0,
                thumbs_down INTEGER NOT NULL DEFAULT 0, score REAL NOT NULL DEFAULT 0, PRIMARY KEY(lesson_id, family))""")
            conn.execute("INSERT INTO meta(key, value) VALUES('schema_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(SCHEMA_VERSION),))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---- build 69 (A4): additive columns and one table, nothing else. schema_version stays 2, so 1.12.3 opens the file as before: it inserts
# with an explicit column list (the new columns have defaults), reads with SELECT *, and ignores a table it does not know.
B69_KEY = "b69_columns"
B69_COLUMNS = (("trig_fix", "TEXT NOT NULL DEFAULT ''"),      # the repaired trigger (JSON), used for MATCHING only; `trig` (signed) is never changed
               ("repaired_at", "REAL NOT NULL DEFAULT 0"),    # when the repair ran (0: never)
               ("flag", "TEXT NOT NULL DEFAULT ''"),          # '' or 'rewrite' (item 70): shown too often without helping, so it is held back
               ("flag_at", "REAL NOT NULL DEFAULT 0"),
               ("last_helped", "REAL NOT NULL DEFAULT 0"),    # when a showing last led to a successful next step
               ("terms", "TEXT NOT NULL DEFAULT ''"))         # extra search words, made when the lesson is SAVED (never at lookup time)
_B69_TABLES = (
    """CREATE TABLE IF NOT EXISTS lesson_run_records(id INTEGER PRIMARY KEY, at REAL NOT NULL, run_id TEXT NOT NULL, lesson_id TEXT NOT NULL,
        step INTEGER NOT NULL DEFAULT 0, moment TEXT NOT NULL DEFAULT 'start', why TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '',
        confidence REAL NOT NULL DEFAULT 0, next_ok INTEGER)""",
    "CREATE INDEX IF NOT EXISTS lesson_run_records_run ON lesson_run_records(run_id)",
    "CREATE INDEX IF NOT EXISTS lesson_run_records_lesson ON lesson_run_records(lesson_id)",
)


def _upgrade_b69(conn: sqlite3.Connection) -> None:
    """Idempotent, additive only. Two processes at once upgrade once (BEGIN IMMEDIATE, then look again)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("SELECT value FROM meta WHERE key=?", (B69_KEY,)).fetchone() is None:
            have = {r[1] for r in conn.execute("PRAGMA table_info(lessons)")}
            for col, decl in B69_COLUMNS:
                if col not in have:
                    conn.execute(f"ALTER TABLE lessons ADD COLUMN {col} {decl}")
            for stmt in _B69_TABLES:
                conn.execute(stmt)
            conn.execute("CREATE INDEX IF NOT EXISTS lessons_flag ON lessons(flag)")
            conn.execute("INSERT INTO meta(key, value) VALUES(?, '1') ON CONFLICT(key) DO UPDATE SET value=excluded.value", (B69_KEY,))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---- build 69 (package W2): `scope_orig` keeps the scope a lesson had before the user widened it (never signed, never read for matching), and
# `lesson_origin` holds one MAC per lesson over (id, source, user_edited): those two columns are not part of the user's signature, so this is
# what stops a program that can only write the database from turning a learned lesson into "typed by the user". schema_version stays 2.
B69B_KEY = "b69_origin"


def _upgrade_b69b(conn: sqlite3.Connection) -> None:
    """Idempotent, additive only. Two processes at once upgrade once (BEGIN IMMEDIATE, then look again)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("SELECT value FROM meta WHERE key=?", (B69B_KEY,)).fetchone() is None:
            if "scope_orig" not in {r[1] for r in conn.execute("PRAGMA table_info(lessons)")}:
                conn.execute("ALTER TABLE lessons ADD COLUMN scope_orig TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE TABLE IF NOT EXISTS lesson_origin(id TEXT PRIMARY KEY, mac TEXT NOT NULL)")
            conn.execute("INSERT INTO meta(key, value) VALUES(?, '1') ON CONFLICT(key) DO UPDATE SET value=excluded.value", (B69B_KEY,))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---- build 104 (QuantLink): which run created a lesson, and what that run touched. Additive only; schema_version stays 2.
# `origin_run` / `origin_kind` are set when a lesson is SAVED by a run (never for typed, imported or synced lessons, so those are never shared);
# `runs.ext_read` is 1 when outside content (a web page, the user's browser, the screen) was read anywhere in the chat; `runs.tools` lists the tool
# names the run called. Nothing here changes how a lesson is matched, ranked or signed.
B104_KEY = "b104_quantlink"
QUANTLINK_REVISION = "2"  # older runs have no proof that tool recording was complete


def _upgrade_b104(conn: sqlite3.Connection) -> None:
    """Idempotent, additive only. Two processes at once upgrade once (BEGIN IMMEDIATE, then look again)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("SELECT 1 FROM meta WHERE key=? AND value=?", (B104_KEY, QUANTLINK_REVISION)).fetchone() is None:
            have = {r[1] for r in conn.execute("PRAGMA table_info(lessons)")}
            for col in ("origin_run", "origin_kind"):
                if col not in have:
                    conn.execute(f"ALTER TABLE lessons ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            have_runs = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
            if "ext_read" not in have_runs:
                conn.execute("ALTER TABLE runs ADD COLUMN ext_read INTEGER NOT NULL DEFAULT 0")
            if "tools" not in have_runs:
                conn.execute("ALTER TABLE runs ADD COLUMN tools TEXT NOT NULL DEFAULT ''")
            if "evidence_complete" not in have_runs:
                conn.execute("ALTER TABLE runs ADD COLUMN evidence_complete INTEGER NOT NULL DEFAULT 0")
            conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (B104_KEY, QUANTLINK_REVISION))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def db_path(home: Path | str) -> Path:
    return Path(home) / "lessons" / DB_NAME


def _adopt_old_path(home: Path) -> None:
    """A database at the first-cut path <home>/wisdom.sqlite3 (never released) moves to lessons/ once, with its -wal and -shm."""
    old, new = home / DB_NAME, db_path(home)
    if old.exists() and not new.exists():
        new.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            try:
                (home / (DB_NAME + suffix)).replace(Path(str(new) + suffix))
            except OSError:
                pass


def connect(home: Path | str) -> sqlite3.Connection:
    """Open (and on first use create) `<home>/lessons/wisdom.sqlite3`: WAL, busy_timeout 30000 (the same as the OS lock), rows as `sqlite3.Row`, autocommit (the
    caller opens `BEGIN IMMEDIATE` itself). The caller closes it. Safe to call from several threads and processes at once."""
    home = Path(home)
    _adopt_old_path(home)
    db_path(home).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path(home)), timeout=5.0, isolation_level=None, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            have = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        except sqlite3.OperationalError:
            have = None
        if have is None:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in _SCHEMA:
                    conn.execute(stmt)
                conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', '1')")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            have = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if int(have[0]) < SCHEMA_VERSION:
            _upgrade(conn)
        if conn.execute("SELECT 1 FROM meta WHERE key=?", (B69_KEY,)).fetchone() is None:
            _upgrade_b69(conn)
        if conn.execute("SELECT 1 FROM meta WHERE key=?", (B69B_KEY,)).fetchone() is None:
            _upgrade_b69b(conn)
        if conn.execute("SELECT 1 FROM meta WHERE key=? AND value=?", (B104_KEY, QUANTLINK_REVISION)).fetchone() is None:
            _upgrade_b104(conn)
        return conn
    except BaseException:
        conn.close()
        raise


# ---- safe full-text queries -------------------------------------------------------------------------------------------
STOPWORDS = frozenset("""a about above after again all also am an and any are as at be because been before being below between both but by
can could did do does doing down during each few for from further had has have having he her here hers him his how i if in into is it its
just me more most my no nor not now of off on once only or other our out over own same she should so some such than that the their them
then there these they this those through to too under until up us very was we were what when where which while who whom why will with
would you your yours please need needs want wants get gets got make makes made using use used thing things something""".split())

_TERM = re.compile(r"[\w.+-]+", re.UNICODE)


def query_terms(text: object, limit: int = MAX_TERMS) -> list[str]:
    """The distinct, lowercase, non-stopword search terms of a text: only [\\w.+-] characters, 2 to 40 long, at most `limit` (24)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in _TERM.findall(unicodedata.normalize("NFKC", str(text or "")).lower()):
        t = raw.strip(".+-")
        if not (MIN_TERM <= len(t) <= MAX_TERM) or t in STOPWORDS or t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= limit:
            break
    return out


def quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def fts_query(text: object, synonyms: dict | None = None) -> str:
    """Any text as a safe FTS5 MATCH string: quoted terms joined with OR ("" when nothing usable is left; the caller then skips
    the search). Operators (AND, OR, NOT, NEAR), column filters, `*`, `^`, quotes and parentheses in `text` are only ever
    plain characters inside a quoted term or are dropped. `synonyms` maps a term to extra terms that also count (each one
    cleaned the same way)."""
    seen: set[str] = set()
    parts: list[str] = []
    for t in query_terms(text):
        for v in (t, *(synonyms or {}).get(t, ())):
            for c in query_terms(v) if v != t else [t]:
                if c not in seen:
                    seen.add(c)
                    parts.append(quote(c))
    return " OR ".join(parts)


def group_query(terms) -> str:
    """One OR query for a group of terms already cleaned by `query_terms`."""
    return " OR ".join(quote(t) for t in terms)


# ---- score (one definition; wisdom.rescore calls it) ------------------------------------------------------------------
def compute_score(helped: int, unhelped: int, thumbs_up: int, thumbs_down: int, source: str, verified_by: str) -> float:
    return (helped - 1.5 * unhelped + 3 * thumbs_up - 4 * thumbs_down + (5 if source in ("user", "correction") else 0)
            + (1 if verified_by in ("test", "retry") else 0))


# ---- meta -------------------------------------------------------------------------------------------------------------
def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return default if row is None else row[0]


def set_meta(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


# ---- the move from lessons/bank.json (1.10.2) -------------------------------------------------------------------------
def _num(v, default: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("not a number")
    return float(v)


def _old_row(x: object, now: float) -> tuple | None:
    """One 1.10.2 lesson as an `lessons` row, or None when it fails validation. Text is copied byte for byte (no folding, no
    stripping), because the user's signature covers it exactly."""
    if not isinstance(x, dict):
        return None
    lid, wrong, works = x.get("id"), x.get("wrong"), x.get("works")
    if not (isinstance(lid, str) and 0 < len(lid) <= 64 and isinstance(wrong, str) and isinstance(works, str)):
        return None
    scope = x.get("scope", "global")
    trigger = x.get("trigger", {})
    if not isinstance(scope, str) or not scope or not isinstance(trigger, dict):
        return None
    try:
        shown, helped, unhelped = (int(_num(x.get(k, 0), 0)) for k in ("shown", "helped", "unhelped"))
        created = _num(x["created"], 0) if "created" in x else now
        last_used = _num(x["last_used"], 0) if x.get("last_used") is not None else created
    except (ValueError, TypeError, OverflowError):
        return None
    approval = x.get("approval") if isinstance(x.get("approval"), str) else ""
    was_approved = x.get("status") == "approved"
    status = "archived" if x.get("archived") else ("verified" if was_approved else "pending")
    verified_by = "migrated" if was_approved else ""
    source = x.get("source") if isinstance(x.get("source"), str) and x.get("source") else "retry"
    if source == "builtin":
        source = "retry"  # the starter pack is built in code; a stored row never claims to be it
    score = compute_score(helped, unhelped, 0, 0, source, verified_by)
    return (lid, wrong, works, "", "", scope, json.dumps(trigger, ensure_ascii=False), "", "", source, status, verified_by, approval,
            1 if x.get("user_edited") else 0, 0, shown, helped, unhelped, 0, 0, score, created, last_used, last_used, "", "")


def migrate_json(home: Path | str) -> dict:
    """Move `<home>/lessons/bank.json` and `state.json` (1.10.2) into the database, once. Returns {"imported", "skipped",
    "already", "backup", "error"}. Never raises: a problem is logged and the old files stay where they are.

    Steps, all under `lessons/.lock` and one BEGIN IMMEDIATE (two processes starting together migrate once):
    copy `lessons/` to `lessons.backup-1.10.2-<yyyymmdd-hhmmss>/`; import every lesson (approved -> verified with verified_by
    "migrated", archived -> archived, everything else pending; ids, counters, dates, scope, trigger, user_edited and the
    signature kept; text byte for byte); import state.json into `meta`; set `meta.migrated_from`. A row that fails validation is
    skipped and counted. `bank.json` is left in place and never read again once migrated."""
    home = Path(home)
    res = {"imported": 0, "skipped": 0, "already": False, "backup": "", "error": ""}
    try:
        lessons = home / "lessons"
        bank_file = lessons / "bank.json"
        conn = connect(home)
        try:
            if get_meta(conn, "migrated_from") is not None:
                res["already"] = True
                return res
            if not bank_file.exists():
                return res
            with runlock.exclusive(lessons / ".lock", timeout=30.0):
                conn.execute("BEGIN IMMEDIATE")
                from . import tripwire  # build 66 (D2): what the move imports is Trigami's own, so the tripwire records it
                tok = tripwire.begin(home, ("lesson", "setting"), conn)
                try:
                    if get_meta(conn, "migrated_from") is not None:  # another process got here first
                        res["already"] = True
                        conn.execute("ROLLBACK")
                        return res
                    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                    backup = home / f"lessons.backup-1.10.2-{stamp}"
                    n = 1
                    while backup.exists():
                        n += 1
                        backup = home / f"lessons.backup-1.10.2-{stamp}-{n}"
                    shutil.copytree(lessons, backup, ignore=shutil.ignore_patterns(".lock", "*.tmp", DB_NAME + "*", "memory"))  # lessons/memory/ (Memory: chat index, pictures) is never copied
                    res["backup"] = str(backup)
                    note = ""
                    try:
                        data = json.loads(bank_file.read_text(encoding="utf-8"))
                        if not isinstance(data, list):
                            raise ValueError("bank.json is not a list")
                    except (OSError, ValueError) as exc:
                        data, note = [], f" (bank.json unreadable: {type(exc).__name__}; the backup has it)"
                    now = time.time()
                    for x in data:
                        row = _old_row(x, now)
                        if row is None:
                            res["skipped"] += 1
                            continue
                        cur = conn.execute(f"INSERT OR IGNORE INTO lessons({', '.join(LESSON_COLUMNS)}) VALUES({', '.join('?' * len(LESSON_COLUMNS))})", row)
                        if cur.rowcount:
                            res["imported"] += 1
                        else:
                            res["skipped"] += 1
                    try:
                        st = json.loads((lessons / "state.json").read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        st = {}
                    if isinstance(st, dict):
                        if "enabled" in st:
                            set_meta(conn, "enabled", "1" if st["enabled"] else "0")
                        off = st.get("disabled_builtin")
                        if isinstance(off, list):
                            set_meta(conn, "disabled_builtin", json.dumps([s for s in off if isinstance(s, str)]))
                        if isinstance(st.get("day"), str):
                            set_meta(conn, "day", st["day"])
                        if isinstance(st.get("new_today"), int) and not isinstance(st["new_today"], bool):
                            set_meta(conn, "new_today", st["new_today"])
                    set_meta(conn, "migrated_from", f"json-1.10.2:{res['imported']} imported, {res['skipped']} skipped, backup {backup.name}{note}")
                    tripwire.finish(tok, conn)
                    conn.execute("COMMIT")
                    tripwire.mirror(tok)
                except BaseException:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
            log.info("Wisdom: moved %d lesson(s) from the 1.10.2 files into wisdom.sqlite3 (%d skipped); backup %s", res["imported"], res["skipped"], res["backup"])
        finally:
            conn.close()
    except Exception as exc:  # never crash start-up; the old files are untouched
        res["error"] = f"{type(exc).__name__}: {exc}"
        log.warning("Wisdom: the move to wisdom.sqlite3 failed (%s); the old files are untouched and it is tried again next start", res["error"])
    return res
