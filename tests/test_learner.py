"""Local learner settings and assignment snapshots, using disposable databases only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.database import connect
from src.environments import setup_environments
from src.learner import (
    DEFAULT_LEARNER_NAME, MAX_SETTINGS_BYTES, load_learner_name,
    save_learner_name, settings_path, validate_learner_name
)
from src.ticketing import TicketStore, setup_tickets
from src.ticket_sync import AssignmentSnapshot, import_assignments, sync_tickets
from test_ticket_sync import assignment, manifest

FIELDS = dict(title="Review backup bucket", description="Inspect fictional settings.",
              priority="medium", service="S3", difficulty="Beginner",
              expected_outcome="Record configuration.")


class LearnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = setup_environments(Path(temp.name) / "lab.db")
        for path in self.paths.values():
            setup_tickets(path)
        self.path = self.paths["sandbox"]
        self.config = settings_path(self.path)
        self.corp = TicketStore(self.paths["corporate"], paths=self.paths)
        self.sandbox = TicketStore(self.path, paths=self.paths)

    def test_fresh_default_no_settings_file(self):
        self.assertEqual(load_learner_name(self.path), DEFAULT_LEARNER_NAME)
        self.assertFalse(self.config.exists())
        tid = self.corp.create(**FIELDS)
        self.assertEqual(self.corp.get(tid)["assignee"], DEFAULT_LEARNER_NAME)
        self.assertFalse(self.config.exists())

    def test_shared_name_and_persistence(self):
        self.assertEqual(save_learner_name(self.path, "  Engineer María Pérez  "), "Engineer María Pérez")
        self.assertEqual(load_learner_name(self.paths["corporate"]), "Engineer María Pérez")
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")), {"display_name": "Engineer María Pérez"})
        for store in (self.sandbox, self.corp, TicketStore(self.paths["corporate"])):
            tid = store.create(**FIELDS)
            self.assertEqual(store.get(tid)["assignee"], "Engineer María Pérez")
        self.assertEqual(load_learner_name(self.path), "Engineer María Pérez")

    def test_validation_rejects_and_preserves_settings(self):
        save_learner_name(self.path, "Original learner")
        prior = self.config.read_bytes()
        for value in (None, 15, [], "", "   ", "x"*61, "John\nDoe", "John\tDoe",
                      "John\x00", "John\u202e", "\ud800"):
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                save_learner_name(self.path, value)
            self.assertEqual(self.config.read_bytes(), prior)
        self.assertEqual(validate_learner_name("x"*60), "x"*60)

    def test_invalid_file_fallback_without_overwrite(self):
        for payload in (b"bad JSON", b"\xff", b"[]", b'{"display_name":null}',
                        b'{"display_name":"", "unexpected":true}', b"x"*(MAX_SETTINGS_BYTES+1),
                        b'{"display_name":"bad\\nname"}'):
            with self.subTest(payload=payload[:40]):
                self.config.write_bytes(payload)
                self.assertEqual(load_learner_name(self.path), DEFAULT_LEARNER_NAME)
                self.assertEqual(self.config.read_bytes(), payload)

    def test_failed_save_preserves_previous_file_and_cleans_temp(self):
        save_learner_name(self.path, "Original learner")
        with patch("src.learner.os.replace", side_effect=OSError("simulated file lock")):
            with self.assertRaises(OSError):
                save_learner_name(self.path, "New learner")
        self.assertEqual(load_learner_name(self.path), "Original learner")
        self.assertEqual(list(self.config.parent.glob(".learner-settings-*.tmp")), [])

    def test_existing_records_including_legacy_name_stay_unchanged(self):
        save_learner_name(self.path, "Engineer John")
        old = self.corp.create(**FIELDS)
        self.corp.update(old, "start")
        self.corp.update(old, "save_notes", notes="Prior findings")
        self.corp.update(old, "complete", resolution="Prior resolution")
        before = self.corp.get(old)
        save_learner_name(self.path, "Engineer Alex")
        new = self.corp.create(**FIELDS)
        self.assertEqual(self.corp.get(old), before)
        self.assertEqual(self.corp.get(new)["assignee"], "Engineer Alex")
        self.assertEqual(self.sandbox.list(), [])

    def test_import_new_assignee_and_repeat_preserve_in_both_environments(self):
        save_learner_name(self.path, "First learner")
        original = assignment()
        import_assignments(self.paths, manifest(original))
        old = self.corp.get(original["id"])
        save_learner_name(self.path, "Next learner")
        sand = assignment(id="PT-000000000002", environment="sandbox")
        inc = assignment(id="PT-000000000003", service="EC2", scenario_key="ec2-stopped-v1",
                         scenario_variant="default", title="Unavailable worker")
        with patch("src.ticket_sync.inbox_url", return_value="https://github.com/example/inbox.git"), \
             patch("src.ticket_sync.fetch_assignments", return_value=AssignmentSnapshot(
                 manifest(original, sand), manifest(inc))):
            self.assertEqual(sync_tickets(self.paths), {"corporate": 1, "sandbox": 1, "existing": 1})
        self.assertEqual(self.corp.get(original["id"]), old)
        self.assertEqual(self.sandbox.get(sand["id"])["assignee"], "Next learner")
        self.assertEqual(self.corp.get(inc["id"])["assignee"], "Next learner")
        self.assertEqual(self.corp.get(inc["id"])["status"], "open")

    def test_setting_does_not_touch_databases(self):
        def snapshot(path):
            with connect(path) as conn:
                return tuple(conn.iterdump())
        before = {env: snapshot(path) for env, path in self.paths.items()}
        save_learner_name(self.path, "Engineer Alex")
        self.assertEqual(before, {env: snapshot(path) for env, path in self.paths.items()})
