import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from src.database import connect
from src.environments import setup_environments
from src.ticketing import TicketStore, setup_tickets, insert_assignment
from src.ticket_numbers import setup_ticket_numbers, format_number
from src.ticket_sync import import_assignments
from src.incidents import setup_incidents, get_incident
from src.scenarios import FixtureBuilder
from src.resource_names import LegacyResourceNames
from src.iam import IAM, setup_iam, object_arn
from src.s3 import StorageProvider
from src.arn_picker import arn_choices
from test_ticket_sync import assignment, manifest


FIELDS = dict(title="Fictional check", description="Inspect resources.", priority="medium",
              service="S3", difficulty="Beginner", expected_outcome="Document results.")


class NumberTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = setup_environments(Path(temp.name) / "lab.db")
        for env, path in self.paths.items():
            setup_tickets(path)
            setup_iam(path, corporate=env == "corporate")
            setup_incidents(path)
        self.corp = TicketStore(self.paths["corporate"], paths=self.paths)
        self.sand = TicketStore(self.paths["sandbox"], paths=self.paths)

    def snapshot(self, path):
        with connect(path) as conn:
            return {r["name"]: [tuple(x) for x in conn.execute(f'SELECT * FROM "{r["name"]}" ORDER BY rowid')]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                    if not r["name"].startswith("sqlite_") and r["name"] != "ticket_numbers"}

    def test_upgrade_reserves_pt_numbers_and_preserves_records(self):
        # Emulate V0.4 records with no number mappings.
        for environment, tid in (("corporate","PT-000000000006"), ("sandbox","PT-000000000007"),
                                 ("corporate","CLD-AAAAAAAAAAAA")):
            with connect(self.paths[environment]) as conn:
                insert_assignment(conn,"main",tid,"2026-01-01T00:00:00+00:00", FIELDS, assignee="Engineer John")
        self.corp.update("CLD-AAAAAAAAAAAA","start")
        self.corp.update("CLD-AAAAAAAAAAAA","save_notes",notes="Prior findings")
        self.corp.update("CLD-AAAAAAAAAAAA","complete",resolution="Prior resolution")
        before = {e:self.snapshot(p) for e,p in self.paths.items()}
        setup_ticket_numbers(self.paths)
        self.assertEqual(self.corp.get("PT-000000000006")["display_id"],"INC0006")
        self.assertEqual(self.sand.get("PT-000000000007")["display_id"],"INC0007")
        local = self.corp.get("CLD-AAAAAAAAAAAA")
        self.assertEqual(local["display_id"],"INC0001")
        self.assertEqual(local["investigation_notes"],"Prior findings")
        first = self.corp.list() + self.sand.list()
        setup_ticket_numbers(self.paths)
        self.assertEqual(first,self.corp.list()+self.sand.list())
        self.assertEqual(before,{e:self.snapshot(p) for e,p in self.paths.items()})

    def test_local_import_collision_and_search(self):
        local = self.corp.create(**FIELDS)
        batch = manifest(assignment(id="PT-000000000001",environment="sandbox"),
                         assignment(id="PT-FFFFFFFFFFFF"))
        import_assignments(self.paths,batch)
        records = self.corp.list()+self.sand.list()
        labels = [r["display_id"] for r in records]
        self.assertEqual(len(set(labels)),3)
        self.assertEqual(self.corp.get(local)["display_id"],"INC0001")
        self.assertEqual(self.corp.catalog(search="inc0001")[0][0]["id"],local)
        self.assertEqual(self.corp.catalog(search=local.lower())[0][0]["id"],local)
        self.assertEqual(self.sand.catalog(search="inc0001")[0],[])
        import_assignments(self.paths,batch)
        self.assertEqual(records,self.corp.list()+self.sand.list())

    def test_concurrent_local_number_allocation_across_environments(self):
        def create(n):
            return (self.corp if n%2 else self.sand).create(**FIELDS)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(create,range(12)))
        labels = {r["display_id"] for r in self.corp.list()+self.sand.list()}
        self.assertEqual(labels,{format_number(n) for n in range(1,13)})
        self.assertEqual(format_number(10000),"INC10000")

    def test_sync_number_failure_rolls_back_both_databases(self):
        with connect(self.paths["corporate"]) as conn:
            conn.execute("CREATE TRIGGER deny_number BEFORE INSERT ON ticket_numbers BEGIN SELECT RAISE(ABORT,'test'); END;")
        from src.ticket_sync import SyncError
        with self.assertRaises(SyncError):
            import_assignments(self.paths,manifest(assignment(id="PT-000000000001",environment="sandbox"),
                                                   assignment(id="PT-000000000002")))
        self.assertEqual(self.corp.list(),[])
        self.assertEqual(self.sand.list(),[])

    def test_legacy_fixture_alias_preserves_iam_and_arn(self):
        fields = {**FIELDS,"service":"IAM","scenario_key":"iam-missing-write-v1","scenario_variant":"default"}
        tid = self.corp.create(**fields)
        with patch.object(FixtureBuilder,"_name",lambda self,purpose:f"northstar-lab-{self.run_id}-{purpose}"):
            self.corp.update(tid,"start")
        path = self.paths["corporate"]
        run = get_incident(path,tid)
        names = {r["purpose"]:r["display_name"] for r in run["resources"]}
        bucket, identity = names["application-logs"], names["developer"]
        arn = object_arn(bucket,"logs/example.log")
        iam = IAM(path)
        decision = iam.decision(identity,"s3:PutObject",arn)
        with connect(path) as conn:
            conn.execute("DELETE FROM ticket_numbers WHERE ticket_id=?",(tid,))
        before = self.snapshot(path)
        setup_ticket_numbers(self.paths)
        alias = LegacyResourceNames(path)
        self.assertEqual(alias.label(bucket),"northstar-inc0001-application-logs (legacy)")
        self.assertEqual(alias.label(identity),"northstar-inc0001-developer (legacy)")
        self.assertEqual(alias.label(identity+"-fix"),"northstar-inc0001-developer-fix (legacy)")
        self.assertEqual(alias.label("northstar-lab-unrelated"),"northstar-lab-unrelated")
        annotated = alias.hint_text(f"Choose {identity}. Enter Resource ARN exactly: {arn}.")
        self.assertIn("northstar-inc0001-developer (legacy)", annotated)
        self.assertIn(f"technical name: {identity}", annotated)
        self.assertTrue(annotated.endswith(f"Enter Resource ARN exactly: {arn}."))
        self.assertEqual(LegacyResourceNames(self.paths["sandbox"]).label(bucket),bucket)
        self.assertEqual(iam.decision(identity,"s3:PutObject",arn),decision)
        self.assertEqual(get_incident(path,tid),run)
        picker = arn_choices(StorageProvider(path).list_resources(),iam.identities(),label=alias.label)
        self.assertIn({"label":"northstar-inc0001-application-logs (legacy)","arn":"arn:aws:s3:::"+bucket,"kind":"bucket","service":"S3"},picker)
        self.assertEqual(self.snapshot(path),before)

    def test_new_incident_names_use_number_and_exact_arns(self):
        tid = self.corp.create(**{**FIELDS,"service":"IAM","scenario_key":"iam-missing-write-v1","scenario_variant":"default"})
        self.corp.update(tid,"start")
        run = get_incident(self.paths["corporate"],tid)
        names = {r["purpose"]:r["display_name"] for r in run["resources"]}
        self.assertEqual(names["developer"],"northstar-inc0001-developer")
        self.assertEqual(names["application-logs"],"northstar-inc0001-application-logs")
        iam = IAM(self.paths["corporate"])
        self.assertEqual(iam.decision(names["developer"],"s3:PutObject",object_arn(names["application-logs"],"logs/test")),"implicit deny")
