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
        created REAL NOT NULL, last_used REAL NOT NULL, updated REAL NOT NULL, model TEXT NOT NULL DEFAULT '', engine TEXT NOT NULL DEFAULT '');
PRAGMA writable_schema=ON;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('schema_version','2');
INSERT INTO "meta" VALUES('auto_approve','safe');
INSERT INTO "meta" VALUES('auto_approve_mac','c063e9c0713c30c16b383dbc6414ed6c7d77af920b3fb72216608d0de6c8f855');
INSERT INTO "meta" VALUES('skills_schema','1');
CREATE TABLE runs(run_id TEXT PRIMARY KEY, project TEXT, started REAL, ended REAL,
        first_try INTEGER, tainted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE scores(lesson_id TEXT NOT NULL, family TEXT NOT NULL, shown INTEGER NOT NULL DEFAULT 0,
                helped INTEGER NOT NULL DEFAULT 0, unhelped INTEGER NOT NULL DEFAULT 0, thumbs_up INTEGER NOT NULL DEFAULT 0,
                thumbs_down INTEGER NOT NULL DEFAULT 0, score REAL NOT NULL DEFAULT 0, PRIMARY KEY(lesson_id, family));
CREATE TABLE shown_log(run_id TEXT, lesson_id TEXT, how TEXT, family TEXT NOT NULL DEFAULT '', PRIMARY KEY(run_id, lesson_id));
CREATE TABLE skill_changes(id INTEGER PRIMARY KEY, at REAL, kind TEXT, name TEXT, before TEXT, after TEXT, why TEXT,
        undone INTEGER NOT NULL DEFAULT 0);
CREATE TABLE skills(
        name TEXT PRIMARY KEY,
        description TEXT NOT NULL,
        tags TEXT NOT NULL DEFAULT '',
        version TEXT NOT NULL DEFAULT '',
        platforms TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        source TEXT NOT NULL,
        trust TEXT NOT NULL,
        scope TEXT NOT NULL DEFAULT 'global',
        has_code INTEGER NOT NULL DEFAULT 0,
        content_hash TEXT NOT NULL,
        approval TEXT NOT NULL DEFAULT '',
        approved_how TEXT NOT NULL DEFAULT '',
        tainted_origin INTEGER NOT NULL DEFAULT 0,
        pinned INTEGER NOT NULL DEFAULT 0,
        shown INTEGER NOT NULL DEFAULT 0, viewed INTEGER NOT NULL DEFAULT 0, helped INTEGER NOT NULL DEFAULT 0, unhelped INTEGER NOT NULL DEFAULT 0,
        score REAL NOT NULL DEFAULT 0,
        model TEXT NOT NULL DEFAULT '', engine TEXT NOT NULL DEFAULT '',
        created REAL NOT NULL, updated REAL NOT NULL, last_used REAL NOT NULL);
CREATE INDEX lessons_status ON lessons(status);
PRAGMA writable_schema=OFF;
COMMIT;
