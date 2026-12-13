"""Stage C: verify the actual ticket workflow, inbox import and fixture safety."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.database import connect
from src.ec2 import Compute, ComputeError, setup_ec2
from src.environments import setup_environments
from src.iam import IAM, IAMError, setup_iam
from src.incidents import get_incident, setup_incidents, incident_context
from src.monitoring import Monitoring, MonitoringError, setup_monitoring
from src.networking import Network, NetworkError, setup_networking
from src.s3 import StorageProvider, StorageError
from src.scenarios import FixtureBuilder, SCENARIOS
from src.ticketing import TicketError, TicketStore, setup_tickets
from src.ticket_sync import AssignmentSnapshot, SyncError, fetch_assignments, import_assignments
from test_ticket_sync import URL, assignment, manifest


def incident_assignment(**changes):
    return assignment(**{**dict(id="PT-000000000101", service="EC2", title="Worker unavailable",
                      scenario_key="ec2-stopped-v1", scenario_variant="default"), **changes})


class IncidentIntegrationTests(unittest.TestCase):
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
            setup_incidents(path)
        self.path = self.paths["corporate"]
        self.store = TicketStore(self.path)

    def create(self, key=None, variant="default", env="corporate", **overrides):
        fields = dict(title="Investigate a service", description="Inspect fictional infrastructure.",
                      priority="medium", service=SCENARIOS[key].service if key in SCENARIOS else "EC2",
                      difficulty="Beginner", expected_outcome="Document the result.",
                      scenario_key=key, scenario_variant=variant)
        fields.update(overrides)
        return TicketStore(self.paths[env], paths=self.paths).create(**fields)

    def snapshot(self, env="corporate", *, infrastructure_only=False):
        with connect(self.paths[env]) as conn:
            return {r["name"]: [tuple(x) for x in conn.execute(f'SELECT * FROM "{r["name"]}" ORDER BY rowid')]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                    if not r["name"].startswith("sqlite_")
                    and (not infrastructure_only or r["name"] not in ("tickets", "ticket_details", "ticket_numbers"))}

    def started(self, key, variant="default", env="corporate"):
        tid = self.create(key, variant, env)
        TicketStore(self.paths[env]).update(tid, "start")
        run = get_incident(self.paths[env], tid)
        self.assertIsNotNone(run)
        return tid, {row["purpose"]: row["resource_id"] for row in run["resources"]}

    def test_local_assignment_is_dormant_until_explicit_start(self):
        before = self.snapshot(infrastructure_only=True)
        tid = self.create("ec2-stopped-v1", "alternate")
        self.assertEqual(self.snapshot(infrastructure_only=True), before)
        self.assertIsNone(get_incident(self.path, tid))
        self.assertEqual(self.store.get(tid)["status"], "open")
        self.store.update(tid, "start")
        run = get_incident(self.path, tid)
        self.assertEqual(run["scenario_variant"], "alternate")
        self.assertEqual(self.store.get(tid)["status"], "in_progress")
        self.assertEqual(Compute(self.path).get(run["resources"][0]["resource_id"])["instance_type"], "t3.small")
        before = self.snapshot()
        with self.assertRaises(TicketError):
            self.store.update(tid, "start")
        self.assertEqual(self.snapshot(), before)

    def test_local_invalid_recipe_variation_or_service_rejected(self):
        before = self.snapshot()
        for key, variant, overrides in (
            ("unknown", "default", {}), ("ec2-stopped-v1", "anything", {}),
            ("ec2-stopped-v1", "default", {"service":"S3"}),
            (None, "alternate", {}), ("ec2-stopped-v1", None, {})):
            with self.subTest(key=key, variant=variant), self.assertRaises(TicketError):
                self.create(key, variant, **overrides)
            self.assertEqual(self.snapshot(), before)

    def test_incident_completion_rejects_unrepaired_state_but_standard_ticket_works(self):
        tid, fixtures = self.started("ec2-stopped-v1")
        self.store.update(tid, "save_notes", notes="Investigating the worker.")
        before = self.snapshot()
        with self.assertRaisesRegex(TicketError, "Resolution checks have not passed"):
            self.store.update(tid, "complete", resolution="Fixed")
        self.assertEqual(self.snapshot(), before)
        standard = self.create()
        self.store.update(standard, "start")
        self.store.update(standard, "complete", resolution="Read-only review")
        self.assertIsNone(get_incident(self.path, standard))
        self.assertEqual(self.store.get(standard)["status"], "resolved")

    def test_active_run_blocks_second_in_same_environment_not_other_environment(self):
        self.started("ec2-stopped-v1")
        second = self.create("s3-recovery-v1")
        before = self.snapshot()
        with self.assertRaisesRegex(TicketError, "already active"):
            self.store.update(second, "start")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.get(second)["status"], "open")
        self.started("s3-recovery-v1", env="sandbox")
        self.assertIsNone(get_incident(self.paths["sandbox"], second))

    def test_failed_start_rolls_back_ticket_and_all_resources(self):
        tid = self.create("ec2-stopped-v1")
        before = self.snapshot()
        create = FixtureBuilder.stopped_instance
        def fail_after(builder):
            create(builder)
            raise sqlite3.IntegrityError("forced failure")
        with patch.object(FixtureBuilder, "stopped_instance", fail_after):
            with self.assertRaisesRegex(TicketError, "No changes were committed"):
                self.store.update(tid, "start")
        self.assertEqual(self.snapshot(), before)
        self.store.update(tid, "start")
        self.assertIsNotNone(get_incident(self.path, tid))

    def test_incident_inbox_import_is_dormant_and_repeat_preserves_local_work(self):
        row = incident_assignment()
        standard = manifest(assignment())
        incidents = manifest(row, {**row, "id":"PT-000000000102", "environment":"sandbox",
                                   "service":"S3", "scenario_key":"s3-recovery-v1", "scenario_variant":"alternate"})
        before = {env:self.snapshot(env, infrastructure_only=True) for env in self.paths}
        counts = import_assignments(self.paths, standard, incidents)
        self.assertEqual(counts, {"corporate":2,"sandbox":1,"existing":0})
        for env in self.paths:
            self.assertEqual(self.snapshot(env, infrastructure_only=True), before[env])
        tid = row["id"]
        self.assertIsNone(get_incident(self.path, tid))
        self.store.update(tid, "start")
        self.store.update(tid, "save_notes", notes="Started investigation")
        saved = self.snapshot()
        # A remote edit with the same ID cannot reassign or mutate local work.
        changed = manifest({**row, "environment":"sandbox", "scenario_variant":"alternate"})
        self.assertEqual(import_assignments(self.paths, standard, changed)["existing"], 2)
        self.assertEqual(self.snapshot(), saved)
        self.assertIsNone(get_incident(self.paths["sandbox"], tid))

    def test_both_manifests_validate_before_writes(self):
        row = incident_assignment()
        before = self.snapshot()
        for invalid in (
            {**row,"scenario_key":"execute.py"}, {**row,"scenario_variant":"custom"},
            {**row,"scenario_key":""}, {**row,"service":"S3"},
            {**row,"command":"delete"}, {**row,"id":assignment()["id"]},
            {**row,"scenario_variant":{"command":"run"}},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(SyncError):
                import_assignments(self.paths, manifest(assignment()), manifest(invalid))
            self.assertEqual(self.snapshot(), before)
        with self.assertRaises(SyncError):
            import_assignments(self.paths, manifest(row))
        self.assertEqual(self.snapshot(), before)

    def test_combined_import_rolls_back_if_incident_insert_fails(self):
        with connect(self.path) as conn:
            conn.execute("CREATE TRIGGER fail_incident BEFORE INSERT ON ticket_details WHEN NEW.scenario_key IS NOT NULL BEGIN SELECT RAISE(ABORT,'test'); END;")
        before = {env:self.snapshot(env) for env in self.paths}
        with self.assertRaises(SyncError):
            import_assignments(self.paths, manifest(assignment(environment="sandbox")), manifest(incident_assignment()))
        self.assertEqual({env:self.snapshot(env) for env in self.paths}, before)

    def test_fetch_optional_manifest_from_same_snapshot(self):
        standard, incidents = manifest(assignment()), manifest(incident_assignment())
        outputs = [b"", b"", b"blob", str(len(standard)).encode(), standard,
                   b"100644 blob abc\tincident-assignments.json", b"blob",
                   str(len(incidents)).encode(), incidents]
        with patch("src.ticket_sync.subprocess.run", side_effect=[Mock(stdout=x) for x in outputs]) as run:
            self.assertEqual(fetch_assignments(URL), AssignmentSnapshot(standard, incidents))
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual(sum("fetch" in cmd for cmd in commands), 1)
            self.assertEqual(commands[-1][-3:], ["cat-file","blob","FETCH_HEAD:incident-assignments.json"])
        outputs[5] = b"120000 blob abc\tincident-assignments.json"
        with patch("src.ticket_sync.subprocess.run", side_effect=[Mock(stdout=x) for x in outputs]):
            with self.assertRaises(SyncError):
                fetch_assignments(URL)

    def test_s3_guard_protects_original_but_allows_delete_marker_removal(self):
        tid, r = self.started("s3-recovery-v1")
        provider = StorageProvider(self.path)
        with self.assertRaisesRegex(StorageError, "active incident"):
            provider.delete_version(r["archive"], r["original-version"])
        with self.assertRaisesRegex(StorageError, "active incident"):
            provider.delete_bucket(r["archive"])
        provider.delete_version(r["archive"], r["delete-marker"])
        self.assertEqual(provider.versions(r["archive"])[0]["version_id"], r["original-version"])
        self.assertEqual(incident_context(get_incident(self.path, tid)), [("Required object key", "documents/recovery.txt")])

    def test_compute_guard_blocks_termination_but_allows_repair(self):
        _, r = self.started("ec2-stopped-v1")
        c = Compute(self.path)
        with self.assertRaisesRegex(ComputeError, "active incident"):
            c.transition(r["worker"], "terminate")
        c.transition(r["worker"], "start")
        self.assertEqual(c.get(r["worker"])["state"], "running")
        # Existing, unrelated resources are not locked by an active incident.
        iid = c.launch("unrelated", "us-west-2", "t3.micro", "Amazon Linux 2023")
        c.transition(iid, "terminate")
        self.assertEqual(c.get(iid)["state"], "terminated")

    def test_iam_guard_protects_identity_but_allows_policy_detach(self):
        _, r = self.started("iam-explicit-deny-v1")
        iam = IAM(self.path)
        iam.attach(r["developer"], r["write-restriction"], remove=True)
        for policy in (r["write-access"], r["read-access"]):
            iam.attach(r["developer"], policy, remove=True)
        with self.assertRaisesRegex(IAMError, "active incident"):
            iam.delete_identity(r["developer"])
        self.assertTrue(iam.actor_exists(r["developer"]))

    def test_network_guard_protects_dedicated_dependencies(self):
        _, r = self.started("vpc-ingress-v1")
        network = Network(self.path)
        for action, purpose in (("delete_vpc","vpc"),("delete_table","route-table"),
                                ("delete_subnet","server-subnet"),("delete_group","server-sg")):
            with self.assertRaisesRegex(NetworkError, "active incident"):
                network.mutate(action, {"id":r[purpose],"confirm":"yes"})
        network.mutate("add_ingress", {"group":r["server-sg"], "protocol":"tcp",
                                       "first_port":"443","last_port":"443","cidr":"10.42.1.0/24"})
        self.assertTrue(network.probe(r["client"],r["server"],"tcp",443)["allowed"])

    def test_alarm_guard_allows_edit_but_not_delete(self):
        _, r = self.started("cloudwatch-threshold-v1")
        monitor = Monitoring(self.path)
        with self.assertRaisesRegex(MonitoringError, "active incident"):
            monitor.delete_alarm(r["cpu-alarm"])
        monitor.save_alarm(r["cpu-alarm"],r["monitor"],80)
        self.assertEqual(next(a for a in monitor.snapshot()[1] if a["name"]==r["cpu-alarm"])["state"],"OK")

    def test_active_role_guard_released_only_after_run_finished(self):
        tid, r = self.started("multiservice-ec2-s3-v1")
        iam = IAM(self.path)
        Compute(self.path).change_role(r["application"], None)
        iam.attach(r["app-role"],r["read-access"],remove=True)
        with self.assertRaisesRegex(IAMError, "active incident"):
            iam.delete_identity(r["app-role"])
        # Simulate the future atomic finish in a disposable database only.
        with connect(self.path) as conn:
            conn.execute("UPDATE incident_runs SET finished_at=started_at WHERE ticket_id=?", (tid,))
        iam.delete_identity(r["app-role"])
        self.assertFalse(iam.actor_exists(r["app-role"]))
