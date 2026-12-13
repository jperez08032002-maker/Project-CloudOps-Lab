"""Local S3-inspired operations. No SDK, network calls or actual encryption."""
import ipaddress
import json
import re
import uuid
from datetime import datetime, timezone
from .incident_guard import protect_active_fixture
from .database import connect
from .providers import SimulatedProvider

REGIONS = ("us-east-1", "us-east-2", "us-west-1", "us-west-2", "eu-west-1", "eu-central-1", "ap-southeast-1")
ENCRYPTIONS = ("SSE-S3", "SSE-KMS")
MAX_CONTENT_BYTES = 65536

class StorageError(ValueError):
    pass

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def valid_bucket_name(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", name) or ".." in name:
        return False
    if name.startswith(("xn--", "sthree-", "amzn-s3-demo-")) or name.endswith(("-s3alias", "--ol-s3", ".mrap", "--x-s3", "--table-s3")):
        return False
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", name)
    return False

class StorageProvider(SimulatedProvider):
    def list_buckets(self):
        return [r for r in self.list_resources() if r["service"] == "S3"]

    def _bucket(self, conn, bucket_id):
        row = conn.execute("SELECT * FROM resources WHERE id=? AND service='S3'", (bucket_id,)).fetchone()
        if row is None:
            raise StorageError("Bucket not found in this environment.")
        return self._resource(row)

    def _event(self, conn, bucket, message):
        conn.execute("INSERT INTO events (resource_id,severity,message,created_at) VALUES (?, 'info', ?, ?)",
                     (bucket["id"], f'{bucket["name"]}: {message}', now()))

    def create_bucket(self, name, region):
        if not valid_bucket_name(name):
            raise StorageError("Bucket names require 3–63 lowercase letters, digits, dots or hyphens; IP-style and reserved names are not allowed.")
        if region not in REGIONS:
            raise StorageError("Select a supported region.")
        with connect(self.database_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM resources WHERE service='S3' AND name=?", (name,)).fetchone():
                raise StorageError("That bucket name already exists in this environment.")
            bucket_id = "s3-" + uuid.uuid4().hex
            config = {"versioning": "Disabled", "encryption": "SSE-S3", "block_public_access": True}
            conn.execute("INSERT INTO resources VALUES (?, ?, 'S3', ?, 'healthy', ?)",
                         (bucket_id, name, region, json.dumps(config)))
            self._event(conn, {"id": bucket_id, "name": name}, "Bucket created")
        return bucket_id

    def configure(self, bucket_id, versioning, encryption, block_public_access):
        if versioning not in ("Disabled", "Enabled", "Suspended") or encryption not in ENCRYPTIONS or not isinstance(block_public_access, bool):
            raise StorageError("Invalid bucket configuration.")
        with connect(self.database_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            bucket = self._bucket(conn, bucket_id)
            previous = bucket["configuration"]["versioning"]
            if (previous == "Disabled" and versioning == "Suspended") or (previous != "Disabled" and versioning == "Disabled"):
                raise StorageError("Versioning can be enabled or suspended, but cannot return to Disabled after enabling.")
            config = {"versioning": versioning, "encryption": encryption, "block_public_access": block_public_access}
            conn.execute("UPDATE resources SET config_json=? WHERE id=?", (json.dumps(config), bucket_id))
            self._event(conn, bucket, "Bucket configuration updated")

    def versions(self, bucket_id):
        with connect(self.database_path) as conn:
            self._bucket(conn, bucket_id)
            return [dict(row) for row in conn.execute("SELECT * FROM s3_objects WHERE bucket_id=? ORDER BY rowid DESC", (bucket_id,))]

    def put_object(self, bucket_id, key, content):
        if not key or len(key.encode("utf-8")) > 1024 or len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
            raise StorageError("Provide an object key up to 1024 bytes and text up to 64 KiB.")
        with connect(self.database_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            bucket = self._bucket(conn, bucket_id)
            mode = bucket["configuration"]["versioning"]
            vid = uuid.uuid4().hex
            if mode != "Enabled":
                conn.execute("DELETE FROM s3_objects WHERE bucket_id=? AND object_key=? AND version_id LIKE 'null-%'", (bucket_id, key))
                vid = "null-" + vid
            conn.execute("INSERT INTO s3_objects VALUES (?, ?, ?, ?, 0, ?)", (vid, bucket_id, key, content, now()))
            self._event(conn, bucket, f"Object written: {key}")

    def _deletion_snapshot(self, conn, bucket, key):
        latest = conn.execute(
            "SELECT version_id FROM s3_objects WHERE bucket_id=? AND object_key=? ORDER BY rowid DESC LIMIT 1",
            (bucket["id"], key)).fetchone()
        return (bucket["configuration"]["versioning"], latest["version_id"] if latest else None)

    def deletion_snapshot(self, bucket_id, key):
        with connect(self.database_path) as conn:
            conn.execute("BEGIN")
            return self._deletion_snapshot(conn, self._bucket(conn, bucket_id), key)

    def delete_object(self, bucket_id, key, expected_snapshot=None):
        if not key or len(key.encode("utf-8")) > 1024:
            raise StorageError("Provide an object key up to 1024 bytes.")
        with connect(self.database_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            bucket = self._bucket(conn, bucket_id)
            if expected_snapshot is not None and self._deletion_snapshot(conn, bucket, key) != expected_snapshot:
                raise StorageError("Object or versioning changed since review. Return to the bucket and review again.")
            mode = bucket["configuration"]["versioning"]
            if mode != "Enabled":
                conn.execute("DELETE FROM s3_objects WHERE bucket_id=? AND object_key=? AND version_id LIKE 'null-%'", (bucket_id, key))
            if mode != "Disabled":
                vid = uuid.uuid4().hex
                if mode == "Suspended":
                    vid = "null-" + vid
                conn.execute("INSERT INTO s3_objects VALUES (?, ?, ?, '', 1, ?)", (vid, bucket_id, key, now()))
            self._event(conn, bucket, f"Object deleted: {key}")

    def delete_version(self, bucket_id, version_id):
        with connect(self.database_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            bucket = self._bucket(conn, bucket_id)
            protect_active_fixture(conn, "S3Version", version_id, StorageError)
            if not conn.execute("DELETE FROM s3_objects WHERE bucket_id=? AND version_id=?", (bucket_id, version_id)).rowcount:
                raise StorageError("Object version not found.")
            self._event(conn, bucket, "Object version permanently removed")

    def delete_bucket(self, bucket_id):
        with connect(self.database_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            bucket = self._bucket(conn, bucket_id)
            protect_active_fixture(conn, "S3", bucket_id, StorageError)
            if conn.execute("SELECT 1 FROM s3_objects WHERE bucket_id=?", (bucket_id,)).fetchone():
                raise StorageError("Empty the bucket, including all versions and delete markers, before deleting it.")
            self._event(conn, bucket, "Bucket deleted")
            conn.execute("UPDATE events SET resource_id=NULL WHERE resource_id=?", (bucket_id,))
            conn.execute("DELETE FROM resources WHERE id=?", (bucket_id,))
