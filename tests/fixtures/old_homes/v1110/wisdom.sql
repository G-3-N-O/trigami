BEGIN TRANSACTION;
CREATE TABLE changes(id INTEGER PRIMARY KEY, at REAL, kind TEXT, lesson_id TEXT, before TEXT, after TEXT,
        why TEXT, undone INTEGER NOT NULL DEFAULT 0);
CREATE TABLE lessons(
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
        created REAL NOT NULL, last_used REAL NOT NULL, updated REAL NOT NULL);
PRAGMA writable_schema=ON;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('schema_version','1');
CREATE TABLE runs(run_id TEXT PRIMARY KEY, project TEXT, started REAL, ended REAL,
        first_try INTEGER, tainted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE shown_log(run_id TEXT, lesson_id TEXT, how TEXT, PRIMARY KEY(run_id, lesson_id));
CREATE INDEX lessons_status ON lessons(status);
PRAGMA writable_schema=OFF;
COMMIT;
