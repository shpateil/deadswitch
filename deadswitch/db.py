import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('webhook', 'telegram', 'ntfy')),
    config_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS switches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    interval_seconds INTEGER NOT NULL CHECK(interval_seconds >= 10),
    grace_seconds INTEGER NOT NULL DEFAULT 0 CHECK(grace_seconds >= 0),
    remind_seconds INTEGER NOT NULL DEFAULT 3600 CHECK(remind_seconds >= 0),
    state TEXT NOT NULL DEFAULT 'armed' CHECK(state IN ('armed', 'grace', 'triggered', 'paused')),
    last_checkin_at REAL NOT NULL,
    next_due_at REAL NOT NULL,
    grace_ends_at REAL NOT NULL,
    paused_remaining REAL,
    triggered_at REAL,
    last_remind_at REAL,
    acked_at REAL,
    grace_notified INTEGER NOT NULL DEFAULT 0,
    checkin_token TEXT NOT NULL UNIQUE,
    public_token TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS switch_channels (
    switch_id INTEGER NOT NULL REFERENCES switches(id) ON DELETE CASCADE,
    channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    PRIMARY KEY (switch_id, channel_id)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    switch_id INTEGER REFERENCES switches(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_switch ON events(switch_id, id DESC);

CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    switch_id INTEGER NOT NULL REFERENCES switches(id) ON DELETE CASCADE,
    channel_id INTEGER REFERENCES channels(id) ON DELETE SET NULL,
    channel_name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'success', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 4,
    next_attempt_at REAL NOT NULL,
    http_status INTEGER,
    response TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_deliveries_due ON deliveries(status, next_attempt_at);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect(path):
    conn = sqlite3.connect(str(path), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


class Database:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self.lock() as c:
            c.executescript(SCHEMA)

    def lock(self):
        return _LockedConn(self)

    def close(self):
        pass


class _LockedConn:
    def __init__(self, db):
        self.db = db
        self.conn = None

    def __enter__(self):
        self.db._lock.acquire()
        self.conn = connect(self.db.path)
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            self.conn.close()
            self.db._lock.release()
        return False


def row_to_dict(row):
    return dict(row) if row is not None else None


def log_event(conn, switch_id, event_type, detail="", now=None):
    now = time.time() if now is None else now
    conn.execute(
        "INSERT INTO events (switch_id, type, detail, created_at) VALUES (?, ?, ?, ?)",
        (switch_id, event_type, detail, now),
    )
