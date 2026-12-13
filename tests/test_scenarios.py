"""Exercise every bounded recipe with the simulator's existing repair providers.

All test data lives in TemporaryDirectory databases, never the learner's lab.
"""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.database import connect
from src.ec2 import Compute, setup_ec2
from src.environments import setup_environments
from src.iam import IAM, object_arn, setup_iam, statement
from src.incidents import IncidentError, activate_incident, get_incident, setup_incidents
from src.monitoring import Monitoring, audit_history, setup_monitoring
from src.networking import Network, setup_networking
from src.s3 import StorageProvider
from src.scenarios import FixtureBuilder, SCENARIOS
from src.ticketing import TicketStore, setup_tickets


class ScenarioCatalogTests(unittest.TestCase):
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
        self.old = self.new_ticket("S3")
        self.store.update(self.old, "start")
        self.store.update(self.old, "save_notes", notes="Preserved earlier observations")
        self.store.update(self.old, "complete", resolution="Historical result")

    def new_ticket(self, service, env="corporate"):
        return TicketStore(self.paths[env], paths=self.paths).create(
            title="Scenario rehearsal", description="Investigate fictional resources.",
            priority="medium", service=service, difficulty="Beginner",
            expected_outcome="Document the result.",
        )

    @staticmethod
    def snapshot(path):
        with connect(path) as conn:
            return {
                r["name"]: [tuple(x) for x in conn.execute(f'SELECT * FROM "{r["name"]}" ORDER BY rowid')]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                if not r["name"].startswith("sqlite_")
            }

    def activate(self, key, variant, env="corporate"):
        path = self.paths[env]
        other = self.paths["sandbox" if env == "corporate" else "corporate"]
        tid = self.new_ticket(SCENARIOS[key].service, env)
        before, untouched = self.snapshot(path), self.snapshot(other)
        rid = activate_incident(path, tid, key, variant)
        run = get_incident(path, tid)
        self.assertEqual(run["id"], rid)
        self.assertEqual(run["scenario_key"], key)
        self.assertEqual(run["scenario_variant"], variant)
        self.assertTrue(run["resources"])
        self.assertEqual(TicketStore(path).get(tid)["status"], "in_progress")
        self.assertEqual(TicketStore(path).get(tid)["started_at"], run["started_at"])
        # Existing rows across every service must survive activation, not just
        # those belonging to the scenario's service. Only this ticket changes.
        after = self.snapshot(path)
        for table, rows in before.items():
            for row in rows:
                if table in ("tickets", "ticket_details") and row[0] == tid:
                    continue
                self.assertIn(row, after[table], table)
        self.assertEqual(self.snapshot(other), untouched)
        self.assertIsNone(get_incident(other, tid))
        with connect(path) as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        # Verify both the persistent run and its variant survive startup.
        setup_incidents(path)
        self.assertEqual(get_incident(path, tid), run)
        self.assertEqual(self.store.get(self.old)["resolution"], "Historical result")
        return {r["purpose"]: r for r in run["resources"]}, SCENARIOS[key].variants[variant]

    def versioning(self, variant):
        r, settings = self.activate("s3-versioning-v1", variant)
        provider = StorageProvider(self.path)
        bid = r["backups"]["resource_id"]
        before = provider.get_resource(bid)["configuration"]
        self.assertEqual(before["versioning"], settings["initial_versioning"])
        self.assertEqual(before["encryption"], "SSE-S3")
        self.assertTrue(before["block_public_access"])
        previous = provider.versions(bid)
        if variant == "alternate":
            self.assertEqual(previous[0]["version_id"], r["retained-version"]["resource_id"])
        provider.configure(bid, "Enabled", "SSE-S3", True)
        self.assertEqual(provider.get_resource(bid)["configuration"]["versioning"], "Enabled")
        self.assertEqual(provider.versions(bid), previous)

    def recovery(self, variant):
        r, settings = self.activate("s3-recovery-v1", variant)
        provider = StorageProvider(self.path)
        bid = r["archive"]["resource_id"]
        self.assertEqual(provider.get_resource(bid)["configuration"]["versioning"], "Enabled")
        versions = provider.versions(bid)
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[0]["delete_marker"], 1)
        self.assertEqual(versions[0]["version_id"], r["delete-marker"]["resource_id"])
        self.assertEqual(versions[1]["version_id"], r["original-version"]["resource_id"])
        self.assertEqual(versions[1]["content"], settings["content"])
        self.assertEqual(versions[0]["object_key"], settings["key"])
        provider.delete_version(bid, versions[0]["version_id"])
        recovered = provider.versions(bid)
        self.assertEqual(recovered, versions[1:])
        self.assertEqual(recovered[0]["delete_marker"], 0)

    def permissions(self, variant, explicit):
        key = "iam-explicit-deny-v1" if explicit else "iam-missing-write-v1"
        r, settings = self.activate(key, variant)
        iam = IAM(self.path)
        user = r["developer"]["resource_id"]
        target, restricted = r["application-logs"]["display_name"], r["restricted"]["display_name"]
        prefix = settings["prefix"]
        arn = object_arn(target, prefix + "/incident.log")
        self.assertTrue(iam.actor_exists(user))
        expected = "explicit deny" if explicit else "implicit deny"
        self.assertEqual(iam.decision(user, "s3:PutObject", arn), expected)
        trail = audit_history(self.path, service="S3", actor=user, result=expected)
        self.assertEqual(len(trail), 1)
        self.assertEqual(trail[0]["resource"], arn)
        self.assertEqual(iam.decision(user, "s3:GetObject", arn), "allow")
        # Remediate via the existing IAM policy creation/attachment or detach control.
        if explicit:
            iam.attach(user, r["write-restriction"]["resource_id"], remove=True)
        else:
            policy = user + "-fix"
            iam.save_policy(policy, statement("Allow", "s3:PutObject", object_arn(target, prefix + "/*")))
            iam.attach(user, policy)
        self.assertEqual(iam.decision(user, "s3:PutObject", arn), "allow")
        self.assertEqual(iam.decision(user, "s3:PutObject", object_arn(target, "private/secret.log")), "implicit deny")
        self.assertEqual(iam.decision(user, "s3:PutObject", object_arn(restricted, prefix + "/incident.log")), "implicit deny")
        self.assertEqual(iam.decision(user, "s3:DeleteObject", arn), "implicit deny")

    def compute(self, variant, stopped):
        key = "ec2-stopped-v1" if stopped else "ec2-status-check-v1"
        r, settings = self.activate(key, variant)
        compute = Compute(self.path)
        iid = r[settings["purpose"]]["resource_id"]
        vm = compute.get(iid)
        self.assertEqual(vm["instance_type"], settings["instance_type"])
        self.assertEqual(vm["state"], "stopped" if stopped else "running")
        self.assertEqual(vm["instance_check"], "Not applicable" if stopped else "Failed")
        if not stopped:
            self.assertEqual(vm["system_check"], "Passed")
        compute.transition(iid, "start" if stopped else "reboot")
        vm = compute.get(iid)
        self.assertEqual(vm["state"], "running")
        self.assertEqual(vm["instance_check"], "Passed")
        self.assertEqual(vm["system_check"], "Passed")

    def ingress(self, variant):
        r, settings = self.activate("vpc-ingress-v1", variant)
        source, destination = r["client"]["resource_id"], r["server"]["resource_id"]
        network = Network(self.path)
        port = settings["port"]
        self.assertTrue(network.probe(source, destination, "tcp", 80)["allowed"])
        blocked = network.probe(source, destination, "tcp", port)
        self.assertFalse(blocked["allowed"])
        self.assertEqual([c["label"] for c in blocked["checks"] if not c["passed"]],
                         ["Destination inbound security group"])
        network.mutate("add_ingress", {"group": r["server-sg"]["resource_id"],
            "protocol": "tcp", "first_port": str(port), "last_port": str(port),
            "cidr": "10.42.1.0/24"})
        self.assertTrue(network.probe(source, destination, "tcp", port)["allowed"])
        self.assertFalse(network.probe(source, destination, "tcp", 22)["allowed"])
        self.assertFalse(network.probe("internet", destination, "tcp", port)["allowed"])

    def alarm(self, variant):
        r, settings = self.activate("cloudwatch-threshold-v1", variant)
        iid, alarm = r["monitor"]["resource_id"], r["cpu-alarm"]["resource_id"]
        monitor = Monitoring(self.path)
        instances, alarms, logs = monitor.snapshot()
        vm = next(row for row in instances if row["id"] == iid)
        a = next(row for row in alarms if row["name"] == alarm)
        self.assertEqual(vm["current_cpu"], settings["cpu"])
        self.assertEqual(vm["state"], "running")
        self.assertEqual(a["threshold"], settings["incorrect_threshold"])
        self.assertEqual(a["state"], "ALARM")
        self.assertTrue(any(l["instance_id"] == iid and l["level"] == "INFO" for l in logs))
        monitor.save_alarm(alarm, iid, settings["required_threshold"])
        instances, alarms, _ = monitor.snapshot()
        a = next(row for row in alarms if row["name"] == alarm)
        self.assertEqual(a["threshold"], settings["required_threshold"])
        self.assertEqual(a["state"], "OK")
        self.assertEqual(next(row for row in instances if row["id"] == iid)["current_cpu"], settings["cpu"])

    def application_write(self, variant):
        r, settings = self.activate("multiservice-ec2-s3-v1", variant)
        vm = r["application"]["resource_id"]
        role = r["app-role"]["resource_id"]
        bid, target = r["application-logs"]["resource_id"], r["application-logs"]["display_name"]
        restricted = r["restricted"]["resource_id"]
        key = settings["prefix"] + "/incident.log"
        compute = Compute(self.path)
        iam = IAM(self.path)
        self.assertEqual(compute.get(vm)["role"], role)
        self.assertEqual(compute.get(vm)["state"], "running")
        self.assertEqual(compute.test_s3(vm, bid, key, "s3:PutObject")["decision"], "implicit deny")
        name = role + "-fix"
        iam.save_policy(name, statement("Allow", "s3:PutObject", object_arn(target, settings["prefix"] + "/*")))
        iam.attach(role, name)
        self.assertEqual(compute.test_s3(vm, bid, key, "s3:PutObject")["decision"], "allow")
        self.assertEqual(compute.test_s3(vm, bid, "private/secret.log", "s3:PutObject")["decision"], "implicit deny")
        self.assertEqual(compute.test_s3(vm, restricted, key, "s3:PutObject")["decision"], "implicit deny")
        self.assertEqual(StorageProvider(self.path).versions(bid), [])

    # Each variant is a separate named test, with a fresh database per case.
    def test_s3_versioning_default(self): self.versioning("default")
    def test_s3_versioning_alternate(self): self.versioning("alternate")
    def test_s3_recovery_default(self): self.recovery("default")
    def test_s3_recovery_alternate(self): self.recovery("alternate")
    def test_iam_missing_write_default(self): self.permissions("default", False)
    def test_iam_missing_write_alternate(self): self.permissions("alternate", False)
    def test_iam_explicit_deny_default(self): self.permissions("default", True)
    def test_iam_explicit_deny_alternate(self): self.permissions("alternate", True)
    def test_ec2_stopped_default(self): self.compute("default", True)
    def test_ec2_stopped_alternate(self): self.compute("alternate", True)
    def test_ec2_status_check_default(self): self.compute("default", False)
    def test_ec2_status_check_alternate(self): self.compute("alternate", False)
    def test_vpc_ingress_default(self): self.ingress("default")
    def test_vpc_ingress_alternate(self): self.ingress("alternate")
    def test_cloudwatch_alarm_default(self): self.alarm("default")
    def test_cloudwatch_alarm_alternate(self): self.alarm("alternate")
    def test_multiservice_default(self): self.application_write("default")
    def test_multiservice_alternate(self): self.application_write("alternate")

    def test_registry_and_variants_are_fixed_and_immutable(self):
        self.assertEqual(len(SCENARIOS), 9)
        for scenario in SCENARIOS.values():
            self.assertEqual(set(scenario.variants), {"default", "alternate"})
            with self.assertRaises(TypeError):
                scenario.variants["invalid"] = {}
            with self.assertRaises(TypeError):
                scenario.variants["default"]["arbitrary"] = "not supported"
        with self.assertRaises(TypeError):
            SCENARIOS["arbitrary"] = None

    def test_invalid_variant_is_rejected_without_writes(self):
        tid = self.new_ticket("IAM")
        before = self.snapshot(self.path)
        for variant in ("", "unknown", {"prefix": "*"}, ["default"], None):
            with self.assertRaises(IncidentError):
                activate_incident(self.path, tid, "iam-missing-write-v1", variant)
            self.assertEqual(self.snapshot(self.path), before)

    def test_multi_fixture_failure_rolls_back_all_related_tables(self):
        tid = self.new_ticket("Multi-service")
        before = self.snapshot(self.path)
        with patch.object(FixtureBuilder, "denied_write", side_effect=sqlite3.IntegrityError("fixture failure")):
            with self.assertRaises(IncidentError):
                activate_incident(self.path, tid, "multiservice-ec2-s3-v1")
        self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(self.store.get(tid)["status"], "open")
        self.assertIsNone(get_incident(self.path, tid))
        activate_incident(self.path, tid, "multiservice-ec2-s3-v1")
        self.assertTrue(get_incident(self.path, tid)["resources"])

    def test_stage_a_run_migrates_to_default_variant_without_changing_fixtures(self):
        tid = self.new_ticket("EC2")
        activate_incident(self.path, tid, "ec2-stopped-v1")
        run = get_incident(self.path, tid)
        # Reconstruct the old Stage A schema in this temporary database only.
        with connect(self.path) as conn:
            conn.execute("ALTER TABLE incident_runs DROP COLUMN scenario_variant")
        setup_incidents(self.path)
        setup_incidents(self.path)
        self.assertEqual(get_incident(self.path, tid), run)

    def test_complex_scenarios_activate_independently_in_both_environments(self):
        corp, _ = self.activate("multiservice-ec2-s3-v1", "default")
        sand, _ = self.activate("multiservice-ec2-s3-v1", "alternate", env="sandbox")
        self.assertNotEqual(corp["app-role"]["resource_id"], sand["app-role"]["resource_id"])
        self.assertFalse(IAM(self.path).actor_exists(sand["app-role"]["resource_id"]))
        self.assertFalse(IAM(self.paths["sandbox"]).actor_exists(corp["app-role"]["resource_id"]))
