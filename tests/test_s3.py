import tempfile
import unittest
from pathlib import Path
from src.database import events
from src.environments import setup_environments
from src.s3 import StorageProvider, StorageError, valid_bucket_name

class StorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sandbox.db"
        self.paths = setup_environments(self.path)
        self.sandbox = StorageProvider(self.paths["sandbox"])
        self.corporate = StorageProvider(self.paths["corporate"])

    def test_environment_isolation_and_seed(self):
        self.assertEqual(self.sandbox.list_buckets(), [])
        self.assertEqual(len(self.corporate.list_buckets()), 3)
        bid = self.sandbox.create_bucket("northstar-backups", "us-west-2")
        self.assertIsNone(self.corporate.get_resource(bid))
        self.assertEqual(events(self.paths["corporate"]), [])
        self.corporate.delete_bucket("s3-corp-backups")
        setup_environments(self.path)
        self.assertEqual(len(self.corporate.list_buckets()), 2)
        self.assertEqual(len(self.sandbox.list_buckets()), 1)

    def test_names_regions_and_defaults(self):
        for name in ("ABc", "ab", "192.168.0.1", "abc..def", "xn--abc", "abc--x-s3"):
            self.assertFalse(valid_bucket_name(name))
            with self.assertRaises(StorageError):
                self.sandbox.create_bucket(name, "us-west-2")
        with self.assertRaises(StorageError):
            self.sandbox.create_bucket("valid-bucket", "invalid")
        bid = self.sandbox.create_bucket("valid-bucket", "us-west-2")
        self.assertEqual(self.sandbox.get_resource(bid)["configuration"],
                         {"versioning": "Disabled", "encryption": "SSE-S3", "block_public_access": True})
        with self.assertRaises(StorageError):
            self.sandbox.create_bucket("valid-bucket", "us-east-1")

    def test_unversioned_overwrite_and_delete(self):
        bid = self.sandbox.create_bucket("training-bucket", "us-west-2")
        self.sandbox.put_object(bid, "logs/a", "first")
        self.sandbox.put_object(bid, "logs/a", "second")
        self.assertEqual([v["content"] for v in self.sandbox.versions(bid)], ["second"])
        with self.assertRaises(StorageError):
            self.sandbox.delete_bucket(bid)
        self.sandbox.delete_object(bid, "logs/a")
        self.sandbox.delete_bucket(bid)
        self.assertIsNone(self.sandbox.get_resource(bid))
        self.assertIn("Bucket deleted", events(self.path)[0]["message"])

    def test_versioning_delete_marker_and_restore(self):
        bid = self.sandbox.create_bucket("training-bucket", "us-west-2")
        self.sandbox.configure(bid, "Enabled", "SSE-KMS", False)
        self.sandbox.put_object(bid, "example.txt", "one")
        self.sandbox.put_object(bid, "example.txt", "two")
        self.sandbox.delete_object(bid, "example.txt")
        versions = self.sandbox.versions(bid)
        self.assertEqual([v["content"] for v in versions], ["", "two", "one"])
        self.assertTrue(versions[0]["delete_marker"])
        self.sandbox.delete_version(bid, versions[0]["version_id"])
        self.assertEqual(self.sandbox.versions(bid)[0]["content"], "two")
        with self.assertRaises(StorageError):
            self.sandbox.configure(bid, "Disabled", "SSE-S3", True)
        with self.assertRaises(StorageError):
            self.sandbox.delete_bucket(bid)

    def test_stale_deletion_snapshot_preserves_new_object(self):
        bid = self.sandbox.create_bucket("review-bucket", "us-west-2")
        self.sandbox.put_object(bid, "key", "first")
        snapshot = self.sandbox.deletion_snapshot(bid, "key")
        self.sandbox.put_object(bid, "key", "second")
        with self.assertRaises(StorageError):
            self.sandbox.delete_object(bid, "key", expected_snapshot=snapshot)
        self.assertEqual(self.sandbox.versions(bid)[0]["content"], "second")
        snapshot = self.sandbox.deletion_snapshot(bid, "key")
        self.sandbox.configure(bid, "Enabled", "SSE-S3", True)
        with self.assertRaises(StorageError):
            self.sandbox.delete_object(bid, "key", expected_snapshot=snapshot)
        self.assertEqual(len(self.sandbox.versions(bid)), 1)
        self.sandbox.delete_object(bid, "key", expected_snapshot=self.sandbox.deletion_snapshot(bid, "key"))
        self.assertTrue(self.sandbox.versions(bid)[0]["delete_marker"])

    def test_suspended_versioning(self):
        bid = self.sandbox.create_bucket("training-bucket", "us-west-2")
        self.sandbox.configure(bid, "Enabled", "SSE-S3", True)
        self.sandbox.put_object(bid, "key", "old")
        self.sandbox.configure(bid, "Suspended", "SSE-S3", True)
        self.sandbox.put_object(bid, "key", "new")
        self.sandbox.put_object(bid, "key", "newer")
        self.assertEqual([v["content"] for v in self.sandbox.versions(bid)], ["newer", "old"])
        self.sandbox.delete_object(bid, "key")
        self.assertEqual([v["content"] for v in self.sandbox.versions(bid)], ["", "old"])

    def test_bounds_and_cross_environment_operations(self):
        bid = self.sandbox.create_bucket("training-bucket", "us-west-2")
        for key, content in (("", "a"), ("é"*513, "a"), ("key", "é"*32769)):
            with self.assertRaises(StorageError):
                self.sandbox.put_object(bid, key, content)
        with self.assertRaises(StorageError):
            self.corporate.put_object(bid, "key", "text")
        self.assertEqual(self.sandbox.versions(bid), [])
