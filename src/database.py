"""Local SQLite persistence. No personal data or external service access."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "cloudops.db"

@contextmanager
def connect(path=DEFAULT_DB):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def initialize(path=DEFAULT_DB):
    with connect(path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS resources (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                service TEXT NOT NULL,
                region TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('healthy','degraded','offline')),
                config_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS tickets (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                priority TEXT NOT NULL CHECK(priority IN ('low','medium','high','critical')),
                status TEXT NOT NULL CHECK(status IN ('open','in_progress','resolved')),
                description TEXT NOT NULL DEFAULT '',
                resolution TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY,
                resource_id TEXT REFERENCES resources(id),
                severity TEXT NOT NULL CHECK(severity IN ('info','warning','error')),
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
        """)

def tickets(path=DEFAULT_DB):
    with connect(path) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM tickets ORDER BY id")]

def events(path=DEFAULT_DB):
    with connect(path) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100")]
