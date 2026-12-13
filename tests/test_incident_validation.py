"""Stage D: objective resolution checks, read-only previews, atomic completion."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.database import connect
from src.ec2 import Compute, setup_ec2
from src.environments import setup_environments
from src.iam import IAM, object_arn, setup_iam, statement
from src.incident_validation import VALIDATORS, completed_report, preview
from src.incidents import activate_incident, get_incident, setup_incidents
from src.monitoring import Monitoring, setup_monitoring
from src.networking import Network, setup_networking
from src.s3 import StorageProvider
from src.scenarios import SCENARIOS
from src.ticketing import TicketStore, TicketError, setup_tickets


class ResolutionTests(unittest.TestCase):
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

    @staticmethod
    def snapshot(path):
        with connect(path) as conn:
            return list(conn.iterdump())

    def create(self, key, variant="default", path=None, internal=False):
        path = path or self.path
        store = TicketStore(path, paths=self.paths)
        ticket = store.create(title="Incident validation", description="Investigate simulated issue.",
            priority="medium", service=SCENARIOS[key].service, difficulty="Beginner", expected_outcome="Repair safely.",
            scenario_key=None if internal else key, scenario_variant=None if internal else variant)
        if internal:
            activate_incident(path, ticket, key, variant)
        else:
            store.update(ticket, "start")
        run = get_incident(path, ticket)
        refs = {r["purpose"]: r["resource_id"] for r in run["resources"]}
        names = {r["purpose"]: r["display_name"] for r in run["resources"]}
        return ticket, refs, names, SCENARIOS[key].variants[variant]

    def reject(self, ticket):
        before = self.snapshot(self.path)
        report = preview(self.path, ticket)
        self.assertFalse(report["passed"], report)
        self.assertTrue(report["checks"])
        self.assertEqual(self.snapshot(self.path), before)
        with self.assertRaisesRegex(TicketError, "Resolution checks have not passed"):
            self.store.update(ticket, "complete", resolution="Not actually repaired")
        self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(self.store.get(ticket)["status"], "in_progress")
        self.assertIsNone(completed_report(self.path, ticket))
        return report

    def accept(self, ticket):
        before = self.snapshot(self.path)
        result = preview(self.path, ticket)
        self.assertTrue(result["passed"], result)
        self.assertEqual(self.snapshot(self.path), before)
        self.assertIsNone(completed_report(self.path, ticket))
        self.store.update(ticket, "save_notes", notes="Verified local resource state.")
        self.store.update(ticket, "complete", resolution="Corrected and verified.")
        row = self.store.get(ticket)
        run = get_incident(self.path, ticket)
        recorded = completed_report(self.path, ticket)
        self.assertEqual(row["status"], "resolved")
        self.assertEqual(row["resolution"], "Corrected and verified.")
        self.assertEqual(row["investigation_notes"], "Verified local resource state.")
        self.assertTrue(recorded["recorded"] and recorded["passed"])
        self.assertEqual(result["checks"], recorded["checks"])
        self.assertEqual(run["finished_at"], row["completed_at"])
        self.assertEqual(recorded["validated_at"], row["completed_at"])
        setup_incidents(self.path)
        self.assertEqual(completed_report(self.path, ticket), recorded)
        return recorded

    def versioning(self, variant):
        t,r,n,s = self.create("s3-versioning-v1",variant)
        self.reject(t)
        storage = StorageProvider(self.path)
        storage.configure(r["backups"],"Enabled","SSE-S3",False)
        self.reject(t)
        storage.configure(r["backups"],"Enabled","SSE-S3",True)
        self.accept(t)

    def recovery(self, variant):
        t,r,n,s = self.create("s3-recovery-v1",variant)
        storage = StorageProvider(self.path)
        self.reject(t)
        # A copied object, even if identical, is not recovery of the original version.
        storage.put_object(r["archive"],s["key"],s["content"])
        self.reject(t)
        copy = storage.versions(r["archive"])[0]["version_id"]
        storage.delete_version(r["archive"],copy)
        storage.delete_version(r["archive"],r["delete-marker"])
        self.accept(t)

    def compute(self, key, variant):
        t,r,n,s = self.create(key,variant)
        self.reject(t)
        Compute(self.path).transition(r[s["purpose"]],"start" if key=="ec2-stopped-v1" else "reboot")
        self.accept(t)

    def permission(self, key, variant):
        t,r,n,s = self.create(key,variant)
        self.reject(t)
        iam = IAM(self.path)
        actor = r["app-role" if key == "multiservice-ec2-s3-v1" else "developer"]
        arn = object_arn(n["application-logs"],s["prefix"]+"/*")
        iam.save_policy("overbroad",statement("Allow","s3:PutObject","*"))
        iam.attach(actor,"overbroad")
        self.reject(t)
        if key == "iam-explicit-deny-v1":
            iam.attach(actor,r["write-restriction"],remove=True)
            self.reject(t)
        iam.attach(actor,"overbroad",remove=True)
        if key != "iam-explicit-deny-v1":
            iam.save_policy("scoped",statement("Allow","s3:PutObject",arn))
            iam.attach(actor,"scoped")
        # A hidden narrow Deny outside the sample keys still blocks full-prefix access.
        iam.save_policy("partial-deny",statement("Deny","s3:PutObject",
                        object_arn(n["application-logs"],s["prefix"]+"/unprobed.txt")))
        iam.attach(actor,"partial-deny")
        self.reject(t)
        iam.attach(actor,"partial-deny",remove=True)
        # Another mutation unrelated to the approved assignment is not acceptable.
        iam.save_policy("extra",statement("Allow","iam:CreatePolicy","*"))
        iam.attach(actor,"extra")
        self.reject(t)
        iam.attach(actor,"extra",remove=True)
        if key == "multiservice-ec2-s3-v1":
            vm = r["application"]
            Compute(self.path).change_role(vm,None)
            self.reject(t)
            Compute(self.path).change_role(vm,actor)
        self.accept(t)
        self.assertEqual(StorageProvider(self.path).versions(r["application-logs"]),[])

    def ingress(self, variant):
        t,r,n,s = self.create("vpc-ingress-v1",variant)
        self.reject(t)
        net = Network(self.path)
        fields = {"group":r["server-sg"],"protocol":"tcp","first_port":str(s["port"]),"last_port":str(s["port"])}
        net.mutate("add_ingress",{**fields,"cidr":"0.0.0.0/0"})
        self.reject(t)
        broad = next(x for x in net.inventory()["rules"] if x["group_id"]==r["server-sg"] and x["direction"]=="inbound" and x["cidr"]=="0.0.0.0/0")
        net.mutate("remove_ingress",{"rule":broad["id"]})
        net.mutate("add_ingress",{**fields,"cidr":"10.42.1.0/24"})
        self.accept(t)

    def alarm(self, variant):
        t,r,n,s = self.create("cloudwatch-threshold-v1",variant)
        self.reject(t)
        m = Monitoring(self.path)
        m.sample(r["monitor"],0)
        self.reject(t)
        m.save_alarm(r["cpu-alarm"],r["monitor"],s["required_threshold"])
        self.reject(t)
        m.sample(r["monitor"],s["cpu"])
        self.accept(t)

    def test_versioning_default(self): self.versioning("default")
    def test_versioning_alternate(self): self.versioning("alternate")
    def test_recovery_default(self): self.recovery("default")
    def test_recovery_alternate(self): self.recovery("alternate")
    def test_stopped_default(self): self.compute("ec2-stopped-v1","default")
    def test_stopped_alternate(self): self.compute("ec2-stopped-v1","alternate")
    def test_status_default(self): self.compute("ec2-status-check-v1","default")
    def test_status_alternate(self): self.compute("ec2-status-check-v1","alternate")
    def test_missing_permission_default(self): self.permission("iam-missing-write-v1","default")
    def test_missing_permission_alternate(self): self.permission("iam-missing-write-v1","alternate")
    def test_explicit_deny_default(self): self.permission("iam-explicit-deny-v1","default")
    def test_explicit_deny_alternate(self): self.permission("iam-explicit-deny-v1","alternate")
    def test_application_default(self): self.permission("multiservice-ec2-s3-v1","default")
    def test_application_alternate(self): self.permission("multiservice-ec2-s3-v1","alternate")
    def test_ingress_default(self): self.ingress("default")
    def test_ingress_alternate(self): self.ingress("alternate")
    def test_alarm_default(self): self.alarm("default")
    def test_alarm_alternate(self): self.alarm("alternate")

    def test_registry_complete(self):
        self.assertEqual(set(VALIDATORS),set(SCENARIOS))

    def test_preview_cannot_authorize_stale_completion_and_guards_release(self):
        t,r,_,_ = self.create("ec2-stopped-v1")
        compute = Compute(self.path)
        compute.transition(r["worker"],"start")
        self.assertTrue(preview(self.path,t)["passed"])
        compute.transition(r["worker"],"stop")
        self.reject(t)
        compute.transition(r["worker"],"start")
        recorded = self.accept(t)
        compute.transition(r["worker"],"terminate")
        self.assertEqual(completed_report(self.path,t),recorded)
        with self.assertRaises(TicketError):
            preview(self.path,t)
        with self.assertRaises(TicketError):
            self.store.update(t,"complete",resolution="Replacement summary")
        self.create("s3-recovery-v1") # same environment unlocked

    def test_wrong_environment_and_unrelated_instance_cannot_satisfy_check(self):
        t,r,_,_ = self.create("ec2-stopped-v1")
        sand = self.paths["sandbox"]
        other,s,_,_ = self.create("ec2-stopped-v1",path=sand)
        Compute(sand).transition(s["worker"],"start")
        before = self.snapshot(sand)
        self.reject(t)
        self.assertEqual(self.snapshot(sand),before)
        with self.assertRaises(TicketError):
            preview(sand,t)
        with self.assertRaises(TicketError):
            TicketStore(sand).update(t,"complete",resolution="Wrong database")
        self.assertEqual(TicketStore(sand).get(other)["status"],"in_progress")

    def test_completed_verification_rolls_back_if_ticket_update_fails(self):
        t,r,_,_ = self.create("ec2-stopped-v1")
        Compute(self.path).transition(r["worker"],"start")
        with connect(self.path) as c:
            c.execute("""CREATE TRIGGER reject_completion BEFORE UPDATE OF status ON tickets
                WHEN NEW.status='resolved' BEGIN SELECT RAISE(ABORT,'simulated commit failure'); END""")
        before=self.snapshot(self.path)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.update(t,"complete",resolution="Recovered")
        self.assertEqual(self.snapshot(self.path),before)
        self.assertIsNone(completed_report(self.path,t))
        self.assertIsNone(get_incident(self.path,t)["finished_at"])

    def test_stage_c_active_database_upgrades_additively(self):
        t,r,_,_ = self.create("ec2-stopped-v1")
        with connect(self.path) as c:
            c.execute("DROP TABLE incident_validations")
        before = get_incident(self.path,t)
        setup_incidents(self.path)
        self.assertEqual(get_incident(self.path,t),before)
        self.reject(t)
        Compute(self.path).transition(r["worker"],"start")
        self.accept(t)

    def test_internal_stage_a_pilot_uses_same_validation(self):
        t,r,_,_ = self.create("ec2-stopped-v1",internal=True)
        self.reject(t)
        Compute(self.path).transition(r["worker"],"start")
        self.accept(t)

    def test_unstarted_and_standard_tickets_have_no_validator(self):
        ticket = self.store.create(title="Dormant",description="Test",priority="low",service="EC2",
            difficulty="Beginner",expected_outcome="Check",scenario_key="ec2-stopped-v1",scenario_variant="default")
        before = self.snapshot(self.path)
        with self.assertRaises(TicketError):
            preview(self.path,ticket)
        self.assertEqual(self.snapshot(self.path),before)
        standard = self.store.create(title="Ordinary",description="Review",priority="low",service="EC2",
                                      difficulty="Beginner",expected_outcome="Check")
        self.store.update(standard,"start")
        with self.assertRaises(TicketError):
            preview(self.path,standard)
        self.store.update(standard,"complete",resolution="Ordinary ticket")
        self.assertIsNone(completed_report(self.path,standard))

    def test_missing_required_fixture_fails_closed(self):
        t,r,_,_ = self.create("ec2-stopped-v1")
        with connect(self.path) as c:
            c.execute("DELETE FROM incident_resources WHERE resource_id=?",(r["worker"],))
        self.reject(t)
