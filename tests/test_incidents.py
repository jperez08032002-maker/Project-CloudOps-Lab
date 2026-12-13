import concurrent.futures
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.database import connect
from src.ec2 import Compute, setup_ec2
from src.environments import setup_environments
from src.iam import setup_iam
from src.incidents import IncidentError, FixtureBuilder, activate_incident, get_incident, setup_incidents
from src.monitoring import setup_monitoring
from src.networking import setup_networking
from src.ticketing import TicketStore, setup_tickets


class IncidentFoundationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = setup_environments(Path(temp.name) / "lab.db")
        for env, path in self.paths.items():
            setup_iam(path, corporate=env == "corporate")
            setup_ec2(path, corporate=env == "corporate")
            setup_networking(path, corporate=env == "corporate")
            setup_monitoring(path, corporate=env == "corporate")
            setup_tickets(path)
        self.path = self.paths["corporate"]
        self.store = TicketStore(self.path)
        # Exercise the migration against existing tickets and resource data.
        self.previous = self.ticket(service="S3")
        self.store.update(self.previous, "start")
        self.store.update(self.previous, "save_notes", notes="Earlier findings")
        self.store.update(self.previous, "complete", resolution="Earlier resolution")
        self.before_migration = self.snapshot(self.path, include_incidents=False)
        for path in self.paths.values():
            setup_incidents(path)

    def ticket(self, env="corporate", service="EC2"):
        return TicketStore(self.paths[env], paths=self.paths).create(
            title="Training assignment", description="Investigate fictional infrastructure.",
            priority="medium", service=service, difficulty="Beginner",
            expected_outcome="Document the result.",
        )

    @staticmethod
    def snapshot(path, include_incidents=True):
        """Compare all preexisting table contents, including non-EC2 services."""
        with connect(path) as conn:
            tables = [
                row["name"] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                )
                if not row["name"].startswith("sqlite_")
                and (include_incidents or not row["name"].startswith("incident_"))
            ]
            return {
                table: [tuple(row) for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
                for table in tables
            }

    def test_additive_migration_is_idempotent_and_has_no_faults(self):
        setup_incidents(self.path)
        self.assertEqual(self.snapshot(self.path, include_incidents=False), self.before_migration)
        self.assertEqual(get_incident(self.path, self.previous), None)
        with connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM incident_runs").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM incident_resources").fetchone()[0], 0)

    def test_activation_creates_only_dedicated_fixture_and_records_start(self):
        tid = self.ticket()
        before = self.snapshot(self.path)
        run_id = activate_incident(self.path, tid, "ec2-stopped-v1")
        run = get_incident(self.path, tid)
        self.assertEqual(run["id"], run_id)
        self.assertEqual(run["scenario_key"], "ec2-stopped-v1")
        self.assertIsNone(run["finished_at"])
        self.assertEqual(len(run["resources"]), 1)
        resource = run["resources"][0]
        vm = Compute(self.path).get(resource["resource_id"])
        self.assertEqual(vm["name"], resource["display_name"])
        self.assertEqual(vm["name"], f"northstar-{self.store.get(tid)['display_id'].lower()}-worker")
        self.assertRegex(vm["id"], r"^i-[0-9a-f]{17}$")
        self.assertEqual(vm["state"], "stopped")
        self.assertEqual(vm["status"], "offline")
        self.assertIsNone(vm["role"])
        self.assertEqual(self.store.get(tid)["status"], "in_progress")
        self.assertEqual(self.store.get(tid)["started_at"], run["started_at"])
        after = self.snapshot(self.path)
        new_tables = {"tickets", "ticket_details", "resources", "ec2_instances",
                      "events", "incident_runs", "incident_resources"}
        for table, rows in before.items():
            if table not in new_tables:
                self.assertEqual(after[table], rows, table)
            elif table in {"resources", "ec2_instances", "events"}:
                self.assertEqual(len(after[table]), len(rows) + 1, table)
                for row in rows:
                    self.assertIn(row, after[table], table)
        self.assertEqual(self.store.get(self.previous)["resolution"], "Earlier resolution")
        self.assertEqual(self.store.get(self.previous)["investigation_notes"], "Earlier findings")
        self.assertEqual(self.store.get(self.previous)["status"], "resolved")

    def test_fixtures_and_run_survive_restart_and_existing_actions(self):
        tid = self.ticket()
        activate_incident(self.path, tid, "ec2-stopped-v1")
        first = get_incident(self.path, tid)
        iid = first["resources"][0]["resource_id"]
        Compute(self.path).transition(iid, "start")
        self.store.update(tid, "save_notes", notes="Started the worker instance.")
        # Reopen through fresh providers and rerun startup migrations.
        setup_ec2(self.path, corporate=True)
        setup_tickets(self.path)
        setup_incidents(self.path)
        self.assertEqual(get_incident(self.path, tid), first)
        self.assertEqual(Compute(self.path).get(iid)["state"], "running")
        self.assertEqual(TicketStore(self.path).get(tid)["investigation_notes"],
                         "Started the worker instance.")

    def test_separate_environments_each_allow_one_active_incident(self):
        corporate, sandbox = self.ticket(), self.ticket(env="sandbox")
        before = self.snapshot(self.paths["sandbox"])
        activate_incident(self.path, corporate, "ec2-stopped-v1")
        self.assertEqual(self.snapshot(self.paths["sandbox"]), before)
        self.assertIsNone(get_incident(self.paths["sandbox"], corporate))
        activate_incident(self.paths["sandbox"], sandbox, "ec2-stopped-v1")
        self.assertIsNone(get_incident(self.path, sandbox))
        self.assertNotEqual(get_incident(self.path, corporate)["resources"],
                            get_incident(self.paths["sandbox"], sandbox)["resources"])

    def test_duplicate_and_second_active_incidents_are_rejected(self):
        first, second = self.ticket(), self.ticket()
        activate_incident(self.path, first, "ec2-stopped-v1")
        before = self.snapshot(self.path)
        for tid in (first, second):
            with self.assertRaises(IncidentError):
                activate_incident(self.path, tid, "ec2-stopped-v1")
            self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(self.store.get(second)["status"], "open")

    def test_unknown_recipe_wrong_service_and_missing_ticket_do_not_write(self):
        tid = self.ticket()
        other = self.ticket(service="S3")
        wrong_env = self.ticket(env="sandbox")
        with connect(self.path) as conn:
            conn.execute("INSERT INTO tickets (id,title,priority,status) VALUES ('legacy','Old','low','open')")
        before = self.snapshot(self.path)
        for target, key in ((tid, "unknown"), (tid, ["ec2-stopped-v1"]),
                            (tid, "ec2-stopped-v1; DROP TABLE resources;"),
                            (other, "ec2-stopped-v1"), (wrong_env, "ec2-stopped-v1"),
                            (self.previous, "ec2-stopped-v1"), ("legacy", "ec2-stopped-v1")):
            with self.subTest(target=target, key=key):
                with self.assertRaises(IncidentError):
                    activate_incident(self.path, target, key)
                self.assertEqual(self.snapshot(self.path), before)

    def test_fixture_name_collision_does_not_reuse_existing_resource(self):
        tid = self.ticket()
        run_id = "a" * 32
        from types import SimpleNamespace
        Compute(self.path).launch(f"northstar-{self.store.get(tid)['display_id'].lower()}-worker",
                                  "us-west-2", "t3.micro", "Amazon Linux 2023")
        before = self.snapshot(self.path)
        with patch("src.incidents.uuid.uuid4", return_value=SimpleNamespace(hex=run_id)):
            with self.assertRaisesRegex(IncidentError, "already exists"):
                activate_incident(self.path, tid, "ec2-stopped-v1")
        self.assertEqual(self.snapshot(self.path), before)

    def test_partial_preparation_failure_rolls_back_every_write(self):
        tid = self.ticket()
        before = self.snapshot(self.path)
        create = FixtureBuilder.stopped_instance
        def fail_after_create(builder):
            create(builder)
            raise sqlite3.IntegrityError("simulated failure")
        with patch.object(FixtureBuilder, "stopped_instance", fail_after_create):
            with self.assertRaisesRegex(IncidentError, "No changes were committed"):
                activate_incident(self.path, tid, "ec2-stopped-v1")
        self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(self.store.get(tid)["status"], "open")
        # A retry after a failed transaction is safe; no active run was left.
        self.assertIsNotNone(activate_incident(self.path, tid, "ec2-stopped-v1"))

    def test_concurrent_starts_do_not_create_two_active_runs(self):
        ids = [self.ticket(), self.ticket()]
        def start(tid):
            try:
                return activate_incident(self.path, tid, "ec2-stopped-v1")
            except IncidentError:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(start, ids))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(sum(get_incident(self.path, tid) is not None for tid in ids), 1)
        self.assertEqual(sum(self.store.get(tid)["status"] == "in_progress" for tid in ids), 1)
