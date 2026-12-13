"""Fresh-install acceptance using only temporary local state and documented sample tickets."""
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.database import connect
from src.environments import setup_environments
from src.learner import load_learner_name, save_learner_name, settings_path
from src.ticketing import TicketStore, setup_tickets
from src.ticket_sync import AssignmentSnapshot, CONFIG_NAME, parse_assignments, sync_tickets, SyncError
from src.ticket_numbers import setup_ticket_numbers

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "private-ticket-inbox.md"


def documented_manifests():
    examples = [block.encode("utf-8") for block in re.findall(r"```json\s*([\s\S]*?)\n```", GUIDE.read_text(encoding="utf-8"))]
    if len(examples) != 3:
        raise AssertionError("Expected the empty, standard and incident manifest examples.")
    return examples


class InstallationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "fresh" / "lab.db"
        self.paths = setup_environments(self.path)
        for path in self.paths.values():
            setup_tickets(path)
        setup_ticket_numbers(self.paths)

    def test_documented_manifests_import_and_repeat(self):
        empty, standard, incident = documented_manifests()
        self.assertEqual(parse_assignments(empty), [])
        ordinary_rows = parse_assignments(standard)
        incident_rows = parse_assignments(incident, incident=True)
        self.assertEqual(len(ordinary_rows), 1)
        self.assertEqual(len(incident_rows), 1)
        self.assertNotEqual(ordinary_rows[0][0], incident_rows[0][0])
        self.assertEqual(TicketStore(self.paths["corporate"]).list(), [])
        self.assertEqual(TicketStore(self.paths["sandbox"]).list(), [])
        save_learner_name(self.path, "Demo Learner")
        url = "https://github.com/example/independent-inbox.git"
        (self.path.parent / CONFIG_NAME).write_text(url, encoding="utf-8")
        def seed_snapshot():
            with connect(self.paths["corporate"]) as conn:
                return [tuple(row) for row in conn.execute("SELECT * FROM resources ORDER BY id")]
        seed = seed_snapshot()
        with patch("src.ticket_sync.fetch_assignments", return_value=AssignmentSnapshot(standard, incident)) as fetch:
            self.assertEqual(sync_tickets(self.paths), {"corporate": 2, "sandbox": 0, "existing": 0})
            store = TicketStore(self.paths["corporate"])
            before = store.list()
            self.assertEqual({row["assignee"] for row in before}, {"Demo Learner"})
            self.assertEqual({row["status"] for row in before}, {"open"})
            self.assertEqual({row["scenario_key"] for row in before}, {None, "ec2-stopped-v1"})
            self.assertEqual(sync_tickets(self.paths), {"corporate": 0, "sandbox": 0, "existing": 2})
            self.assertEqual(store.list(), before)
            self.assertEqual(fetch.call_count, 2)
            fetch.assert_called_with(url)
        self.assertEqual(seed_snapshot(), seed)
        self.assertEqual(TicketStore(self.paths["sandbox"]).list(), [])

    def test_unconfigured_inbox_never_fetches_and_does_not_create_config(self):
        self.assertEqual(load_learner_name(self.path), "Engineer")
        self.assertFalse(settings_path(self.path).exists())
        with patch("src.ticket_sync.fetch_assignments") as fetch:
            with self.assertRaises(SyncError):
                sync_tickets(self.paths)
            fetch.assert_not_called()
        self.assertFalse((self.path.parent / CONFIG_NAME).exists())
        for path in self.paths.values():
            self.assertEqual(TicketStore(path).list(), [])


@unittest.skipUnless(importlib.util.find_spec("flask"), "Flask must be installed to run web integration tests")
class InstallationWebTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        from app import create_app
        self.create_app = create_app

    def test_fresh_views_and_offline_defaults(self):
        path = self.root / "fresh" / "lab.db"
        corporate = path.with_name("lab-corporate.db")
        with patch("app.sync_tickets") as sync:
            app = self.create_app(path)
            app.testing = True
            client = app.test_client()
            for env in ("sandbox", "corporate"):
                for route in ("/", "/resources", "/resources?view=inventory", "/s3", "/ec2", "/iam",
                              "/vpc", "/monitoring?view=cloudwatch", "/monitoring?view=cloudtrail",
                              "/tickets", "/progress", "/settings", "/about"):
                    suffix = "&" if "?" in route else "?"
                    with self.subTest(env=env, route=route):
                        self.assertEqual(client.get(route + suffix + "env=" + env).status_code, 200)
                self.assertIn(b"Welcome, Engineer.", client.get("/?env=" + env).data)
                self.assertEqual(client.get("/health?env=" + env).json["mode"], "simulation")
            sync.assert_not_called()
        self.assertEqual(TicketStore(path).list(), [])
        self.assertEqual(TicketStore(corporate).list(), [])
        for db, expected in ((path, 0), (corporate, 6)):
            with connect(db) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0], expected)
        with connect(corporate) as conn:
            names = {r["name"] for r in conn.execute("SELECT name FROM resources")}
        self.assertIn("northstar-backups", names)
        self.assertIn("northstar-web-01", names)
        self.assertFalse(settings_path(path).exists())
        self.assertFalse((path.parent / CONFIG_NAME).exists())

    def test_independent_installations_and_restart_preserve_only_local_data(self):
        from src.ticketing import TicketStore
        first = self.root / "first" / "lab.db"
        second = self.root / "second" / "lab.db"
        self.create_app(first)
        save_learner_name(first, "Fixture One")
        ticket = TicketStore(first).create(title="Independent ticket", description="Fictional task",
                                          service="S3", priority="medium", difficulty="Beginner",
                                          expected_outcome="Record the result.")
        self.create_app(second)
        first_again = self.create_app(first).test_client()
        self.assertIn(b"Welcome, Fixture One.", first_again.get("/").data)
        self.assertEqual(TicketStore(first).get(ticket)["assignee"], "Fixture One")
        self.assertEqual(load_learner_name(second), "Engineer")
        self.assertFalse(settings_path(second).exists())
        self.assertEqual(TicketStore(second).list(), [])
        self.assertEqual(TicketStore(second.with_name("lab-corporate.db")).list(), [])
        self.assertFalse((second.parent / CONFIG_NAME).exists())
        # An explicit but unconfigured sync must not prevent startup or invoke transport.
        with patch("src.ticket_sync.fetch_assignments") as fetch, patch("builtins.print"):
            client = self.create_app(second, sync_on_start=True).test_client()
            self.assertEqual(client.get("/health").status_code, 200)
            fetch.assert_not_called()
