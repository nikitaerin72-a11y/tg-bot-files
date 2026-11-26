import sqlite3
from contextlib import contextmanager


SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, username TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, file_id TEXT NOT NULL,
    original TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL,
    version TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS downloads (
    user_id INTEGER NOT NULL REFERENCES users(id),
    file_id INTEGER NOT NULL REFERENCES files(id),
    received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, file_id)
);
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    demo_type TEXT NOT NULL, demo_id TEXT NOT NULL, file_id TEXT NOT NULL,
    original TEXT NOT NULL, description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS drafts (
    user_id INTEGER PRIMARY KEY, step TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS broadcasts (
    id INTEGER PRIMARY KEY, admin_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
    reported INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS deliveries (
    broadcast_id INTEGER NOT NULL REFERENCES broadcasts(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY (broadcast_id, user_id)
);
CREATE INDEX IF NOT EXISTS deliveries_pending ON deliveries(status, broadcast_id, user_id);
"""


class Storage:
    def __init__(self, path):
        self.path = path
        with self.connection() as db:
            db.executescript(SCHEMA)
            db.execute("UPDATE deliveries SET status='unknown' WHERE status='sending'")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def rows(self, sql, *args):
        with self.connection() as db:
            return db.execute(sql, args).fetchall()

    def one(self, sql, *args):
        with self.connection() as db:
            return db.execute(sql, args).fetchone()

    def write(self, sql, *args):
        with self.connection() as db:
            result = db.execute(sql, args)
            return result.lastrowid
