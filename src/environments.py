"""Separate local databases for V0.2; V0.1 data is not migrated or changed."""
from pathlib import Path
from .database import DEFAULT_DB, initialize, connect
import json

ENVIRONMENTS = {"sandbox": "Sandbox", "corporate": "Corporate"}

def setup_environments(database_path=None):
    # Explicit test/custom path remains the sandbox path.
    sandbox = Path(database_path) if database_path is not None else DEFAULT_DB.with_name("cloudops-v02-sandbox.db")
    corporate = sandbox.with_name(sandbox.stem + "-corporate.db") if database_path is not None else DEFAULT_DB.with_name("cloudops-v02-corporate.db")
    for path in (sandbox, corporate):
        initialize(path)
        with connect(path) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS lab_metadata (key TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS s3_objects (
                    version_id TEXT PRIMARY KEY,
                    bucket_id TEXT NOT NULL REFERENCES resources(id),
                    object_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    delete_marker INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS s3_object_lookup ON s3_objects(bucket_id, object_key);
                CREATE UNIQUE INDEX IF NOT EXISTS s3_bucket_name ON resources(name) WHERE service='S3';
            """)
    with connect(corporate) as conn:
        if conn.execute("INSERT OR IGNORE INTO lab_metadata VALUES ('corporate_seed_v1')").rowcount:
            configuration = json.dumps({"versioning": "Enabled", "encryption": "SSE-S3", "block_public_access": True})
            conn.executemany("INSERT INTO resources VALUES (?, ?, 'S3', ?, 'healthy', ?)", [
                ("s3-corp-logs", "northstar-application-logs", "us-west-2", configuration),
                ("s3-corp-backups", "northstar-backups", "us-east-1", configuration),
                ("s3-corp-docs", "northstar-internal-documents", "us-west-2", configuration),
            ])
            conn.executemany("INSERT INTO s3_objects VALUES (?, ?, ?, ?, 0, ?)", [
                ("seed-log-1", "s3-corp-logs", "app/startup.log", "INFO: application started", "2026-01-01T00:00:00+00:00"),
                ("seed-doc-1", "s3-corp-docs", "welcome.txt", "Fictional Northstar internal training data.", "2026-01-01T00:00:00+00:00"),
            ])
    return {"sandbox": sandbox, "corporate": corporate}
