BEGIN TRANSACTION;
CREATE TABLE chats(rowid INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, turn INTEGER NOT NULL,
  project TEXT NOT NULL, at REAL NOT NULL, task TEXT NOT NULL, answer TEXT NOT NULL, UNIQUE(chat_id, turn));
PRAGMA writable_schema=ON;
CREATE TABLE facts(id TEXT PRIMARY KEY, text TEXT NOT NULL, scope TEXT NOT NULL,
  source TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('schema_version','1');
INSERT INTO "meta" VALUES('migrated_global','1794744595:0:0');
INSERT INTO "meta" VALUES('backfilled_chats','1794744595:0');
CREATE INDEX facts_scope ON facts(scope);
CREATE INDEX chats_project ON chats(project, at);
PRAGMA writable_schema=OFF;
COMMIT;
