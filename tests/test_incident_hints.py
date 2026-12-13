"""Stage E: progressive, isolated, optional guided troubleshooting."""
import tempfile
import unittest
from pathlib import Path

from src.database import connect
from src.ec2 import Compute, setup_ec2
from src.environments import setup_environments
from src.incident_hints import HINTS, TITLES, hint_view, reveal_next_hint
from src.incident_validation import completed_report, preview
from src.incidents import get_incident, setup_incidents
from src.iam import setup_iam
from src.monitoring import setup_monitoring
from src.networking import setup_networking
from src.scenarios import SCENARIOS
from src.ticketing import TicketStore, TicketError, setup_tickets


class HintTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = setup_environments(Path(temp.name) / "lab.db")
        for env,path in self.paths.items():
            setup_iam(path, corporate=env=="corporate")
            setup_ec2(path, corporate=env=="corporate")
            setup_networking(path, corporate=env=="corporate")
            setup_monitoring(path, corporate=env=="corporate")
            setup_tickets(path)
            setup_incidents(path)
        self.path = self.paths["corporate"]
        self.store = TicketStore(self.path)

    def create(self, key=None, variant="default", path=None, start=True):
        path = path or self.path
        store = TicketStore(path, paths=self.paths)
        tid = store.create(title="Hint exercise",description="Investigate the assigned resources.",
            priority="medium",service=SCENARIOS[key].service if key else "EC2",difficulty="Beginner",
            expected_outcome="Verify the expected repair.", scenario_key=key,
            scenario_variant=variant if key else None)
        if start:
            store.update(tid,"start")
        return tid

    @staticmethod
    def snapshot(path, exclude_progress=False):
        with connect(path) as c:
            return {
                r["name"]: [tuple(row) for row in c.execute(f'SELECT * FROM "{r["name"]}" ORDER BY rowid')]
                for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                if not r["name"].startswith("sqlite_") and
                    (not exclude_progress or r["name"] != "incident_hint_progress")
            }

    def exercise(self,key,variant):
        tid=self.create(key,variant)
        run=get_incident(self.path,tid)
        resources={r["purpose"]:r["display_name"] for r in run["resources"]}
        before=self.snapshot(self.path,True)
        original=preview(self.path,tid)["checks"]
        self.assertEqual(hint_view(self.path,tid),{"count":0,"total":3,"hints":()})
        self.assertEqual(self.snapshot(self.path,True),before)
        discovered=[]
        for i,title in enumerate(TITLES):
            self.assertEqual(reveal_next_hint(self.path,tid,str(i)),i+1)
            state=hint_view(self.path,tid)
            self.assertEqual(state["count"],i+1)
            self.assertEqual(len(state["hints"]),i+1)
            self.assertEqual(state["hints"][-1]["title"],title)
            self.assertEqual(list(state["hints"][:-1]),discovered)
            discovered.append(state["hints"][-1])
            self.assertTrue(all(isinstance(step,str) and step for step in state["hints"][-1]["steps"]))
            # Repeat stale POST: never skip a tier.
            self.assertEqual(reveal_next_hint(self.path,tid,str(i)),i+1)
            self.assertEqual(hint_view(self.path,tid),state)
            self.assertEqual(self.snapshot(self.path,True),before)
        full=" ".join(step for h in discovered for step in h["steps"])
        first=" ".join(discovered[0]["steps"])
        guided=" ".join(discovered[2]["steps"])
        self.assertIn("Check resolution",guided)
        settings=SCENARIOS[key].variants[variant]
        if key.startswith("ec2-"):
            name=resources[settings["purpose"]]
            action="Start instance" if key=="ec2-stopped-v1" else "Reboot instance"
            self.assertIn(name,first)
            self.assertIn(action,guided)
            self.assertNotIn(action,first)
        elif key=="s3-versioning-v1":
            self.assertIn(resources["backups"],first)
            self.assertIn("Save configuration",guided)
            self.assertNotIn("Save configuration",first)
            if variant=="alternate":
                self.assertIn("backup/check.txt",guided)
        elif key=="s3-recovery-v1":
            self.assertIn(resources["archive"],first)
            self.assertIn(settings["key"],guided)
            self.assertIn("Permanently delete version",guided)
            self.assertNotIn("Permanently delete version",first)
        elif key in ("iam-missing-write-v1","multiservice-ec2-s3-v1"):
            role=key.startswith("multiservice")
            actor=resources["app-role" if role else "developer"]
            arn=f"arn:aws:s3:::{resources['application-logs']}/{settings['prefix']}/*"
            self.assertIn(actor,guided)
            self.assertIn(arn,guided)
            self.assertIn("Create visual policy",guided)
            self.assertNotIn(arn,first)
            if role:
                self.assertIn(resources["application"],first)
                self.assertIn("Test S3 access",guided)
        elif key=="iam-explicit-deny-v1":
            self.assertIn(resources["write-restriction"],guided)
            self.assertNotIn(resources["write-restriction"],first)
            self.assertIn("Detach",guided)
        elif key=="vpc-ingress-v1":
            self.assertIn(resources["client"],full)
            self.assertIn(resources["server-sg"],guided)
            self.assertIn(f"Start port: {settings['port']}",guided)
            self.assertIn("Source CIDR: 10.42.1.0/24",guided)
            self.assertNotIn("Add inbound rule",first)
        elif key=="cloudwatch-threshold-v1":
            self.assertIn(resources["cpu-alarm"],first)
            self.assertIn(f"CPU threshold (%) to {settings['required_threshold']}",guided)
            self.assertIn("Save alarm",guided)
            self.assertNotIn("Save alarm",first)
        self.assertEqual(preview(self.path,tid)["checks"],original)
        self.assertEqual(self.snapshot(self.path,True),before)
        self.assertFalse(preview(self.path,tid)["passed"])

    def test_versioning_default(self): self.exercise("s3-versioning-v1","default")
    def test_versioning_alternate(self): self.exercise("s3-versioning-v1","alternate")
    def test_recovery_default(self): self.exercise("s3-recovery-v1","default")
    def test_recovery_alternate(self): self.exercise("s3-recovery-v1","alternate")
    def test_stopped_default(self): self.exercise("ec2-stopped-v1","default")
    def test_stopped_alternate(self): self.exercise("ec2-stopped-v1","alternate")
    def test_status_default(self): self.exercise("ec2-status-check-v1","default")
    def test_status_alternate(self): self.exercise("ec2-status-check-v1","alternate")
    def test_missing_default(self): self.exercise("iam-missing-write-v1","default")
    def test_missing_alternate(self): self.exercise("iam-missing-write-v1","alternate")
    def test_deny_default(self): self.exercise("iam-explicit-deny-v1","default")
    def test_deny_alternate(self): self.exercise("iam-explicit-deny-v1","alternate")
    def test_role_default(self): self.exercise("multiservice-ec2-s3-v1","default")
    def test_role_alternate(self): self.exercise("multiservice-ec2-s3-v1","alternate")
    def test_vpc_default(self): self.exercise("vpc-ingress-v1","default")
    def test_vpc_alternate(self): self.exercise("vpc-ingress-v1","alternate")
    def test_alarm_default(self): self.exercise("cloudwatch-threshold-v1","default")
    def test_alarm_alternate(self): self.exercise("cloudwatch-threshold-v1","alternate")

    def test_registry_complete_and_immutable(self):
        self.assertEqual(set(HINTS),set(SCENARIOS))
        with self.assertRaises(TypeError):
            HINTS["arbitrary"]=None

    def test_assigned_standard_completed_and_missing_ticket_have_no_hints(self):
        assigned=self.create("ec2-stopped-v1",start=False)
        standard=self.create()
        self.store.update(standard,"complete",resolution="Ordinary")
        for tid in (assigned,standard,"missing"):
            before=self.snapshot(self.path)
            self.assertIsNone(hint_view(self.path,tid))
            with self.assertRaises(TicketError):
                reveal_next_hint(self.path,tid,"0")
            self.assertEqual(self.snapshot(self.path),before)

    def test_forged_or_skipped_tier_rejected(self):
        tid=self.create("ec2-stopped-v1")
        before=self.snapshot(self.path)
        for raw in ("1","2","3","-1","",None,0,"0.0"):
            with self.subTest(raw=raw),self.assertRaises(TicketError):
                reveal_next_hint(self.path,tid,raw)
            self.assertEqual(self.snapshot(self.path),before)
        reveal_next_hint(self.path,tid,"0")
        before=self.snapshot(self.path)
        with self.assertRaises(TicketError):
            reveal_next_hint(self.path,tid,"2")
        self.assertEqual(self.snapshot(self.path),before)

    def test_environment_and_incident_isolation(self):
        corporate=self.create("iam-missing-write-v1")
        other=self.paths["sandbox"]
        sandbox=self.create("iam-missing-write-v1","alternate",other)
        unchanged=self.snapshot(other)
        reveal_next_hint(self.path,corporate,"0")
        self.assertIsNone(hint_view(other,corporate))
        with self.assertRaises(TicketError):
            reveal_next_hint(other,corporate,"0")
        self.assertEqual(self.snapshot(other),unchanged)
        self.assertEqual(hint_view(other,sandbox)["count"],0)
        reveal_next_hint(other,sandbox,"0")
        self.assertNotEqual(hint_view(self.path,corporate),hint_view(other,sandbox))

    def test_upgrade_active_run_and_restart_persist_reveals(self):
        tid=self.create("ec2-stopped-v1")
        with connect(self.path) as c:
            c.execute("DROP TABLE incident_hint_progress")
        before=self.snapshot(self.path,True)
        setup_incidents(self.path)
        self.assertEqual(self.snapshot(self.path,True),before)
        self.assertEqual(hint_view(self.path,tid)["count"],0)
        reveal_next_hint(self.path,tid,"0")
        reveal_next_hint(self.path,tid,"1")
        progress=hint_view(self.path,tid)
        setup_incidents(self.path)
        self.assertEqual(hint_view(self.path,tid),progress)
        self.assertEqual(self.snapshot(self.path,True),before)

    def test_completion_with_or_without_hints_needs_actual_repair(self):
        for count in (0,3):
            tid=self.create("ec2-stopped-v1")
            for i in range(count):
                reveal_next_hint(self.path,tid,str(i))
            before=self.snapshot(self.path)
            with self.assertRaisesRegex(TicketError,"Resolution checks have not passed"):
                self.store.update(tid,"complete",resolution="Not repaired")
            self.assertEqual(self.snapshot(self.path),before)
            vm=get_incident(self.path,tid)["resources"][0]["resource_id"]
            Compute(self.path).transition(vm,"start")
            self.store.update(tid,"complete",resolution="Repaired")
            self.assertTrue(completed_report(self.path,tid)["passed"])
            self.assertIsNone(hint_view(self.path,tid))
            before=self.snapshot(self.path)
            with self.assertRaises(TicketError):
                reveal_next_hint(self.path,tid,"0")
            self.assertEqual(self.snapshot(self.path),before)

    def test_missing_resource_reference_safe_unavailable(self):
        tid=self.create("ec2-stopped-v1")
        with connect(self.path) as c:
            c.execute("DELETE FROM incident_resources WHERE run_id=?",(get_incident(self.path,tid)["id"],))
        self.assertIsNone(hint_view(self.path,tid))
        before=self.snapshot(self.path)
        with self.assertRaises(TicketError):
            reveal_next_hint(self.path,tid,"0")
        self.assertEqual(self.snapshot(self.path),before)
