import tempfile
import unittest
from pathlib import Path
from src.database import connect, initialize, tickets
from src.environments import setup_environments
from src.ticketing import TicketStore, TicketError, TicketNotFound, setup_tickets

class TicketFoundationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = setup_environments(Path(temp.name) / "lab.db")
        for path in self.paths.values():
            setup_tickets(path)
        self.store = TicketStore(self.paths["corporate"])
        self.fields = dict(title="Inspect application logs", description="Inspect the fictional logs bucket.",
                           priority="medium", service="S3", difficulty="Beginner",
                           expected_outcome="Document the current versioning setting.")

    def test_creation_persists_metadata_and_default_state(self):
        tid = self.store.create(**self.fields)
        self.assertRegex(tid, r"^CLD-[0-9A-F]{12}$")
        row = TicketStore(self.paths["corporate"]).list()[0]
        self.assertEqual(row["id"], tid)
        self.assertEqual(row["status"], "open")
        self.assertEqual(row["assignee"], "Engineer")
        self.assertEqual(row["investigation_notes"], "")
        self.assertEqual(row["resolution"], "")
        self.assertIsNone(row["started_at"])
        self.assertIsNone(row["completed_at"])
        self.assertTrue(row["assigned_at"].endswith("+00:00"))
        for key, value in self.fields.items():
            self.assertEqual(row[key], value)

    def test_environment_isolation(self):
        self.store.create(**self.fields)
        self.assertEqual(TicketStore(self.paths["sandbox"]).list(), [])
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(len(tickets(self.paths["corporate"])), 1)

    def test_unique_ids(self):
        first = self.store.create(**self.fields)
        second = self.store.create(**self.fields)
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.store.list()), 2)

    def test_validation_rejects_invalid_fields_without_mutation(self):
        for name, value in (("title", " "), ("title", "x"*121), ("description", ""), ("description", "x"*4001),
                            ("priority", "invalid"), ("service", "other"), ("difficulty", "other"),
                            ("expected_outcome", ""), ("expected_outcome", "x"*2001)):
            with self.subTest(name=name, value=str(value)[:20]):
                with self.assertRaises(TicketError):
                    self.store.create(**{**self.fields, name:value})
        self.assertEqual(self.store.list(), [])

    def test_additive_setup_preserves_legacy_records_and_infrastructure(self):
        path = self.paths["corporate"]
        with connect(path) as conn:
            conn.execute("INSERT INTO tickets (id,title,priority,status,description,resolution) VALUES (?,?,?,?,?,?)",
                         ("old-1","Old training record","low","resolved","Old description","Old resolution"))
            old_resources = [tuple(x) for x in conn.execute("SELECT * FROM resources ORDER BY id")]
            old_objects = [tuple(x) for x in conn.execute("SELECT * FROM s3_objects ORDER BY version_id")]
        self.store.create(**self.fields)
        setup_tickets(path)
        initialize(path)
        setup_tickets(path)
        rows = {r["id"]:r for r in self.store.list()}
        self.assertEqual(rows["old-1"]["resolution"], "Old resolution")
        self.assertEqual(rows["old-1"]["status"], "resolved")
        self.assertEqual(len(rows), 2)
        with connect(path) as conn:
            self.assertEqual([tuple(x) for x in conn.execute("SELECT * FROM resources ORDER BY id")], old_resources)
            self.assertEqual([tuple(x) for x in conn.execute("SELECT * FROM s3_objects ORDER BY version_id")], old_objects)

    def test_sql_and_html_like_text_are_stored_as_data(self):
        title = "'; DROP TABLE tickets; -- <script>"
        self.store.create(**{**self.fields, "title":title})
        self.assertEqual(self.store.list()[0]["title"], title)

    def test_lifecycle_start_notes_complete_and_persistence(self):
        tid = self.store.create(**self.fields)
        self.store.update(tid, "start")
        row = self.store.list()[0]
        self.assertEqual(row["status"], "in_progress")
        self.assertTrue(row["started_at"].endswith("+00:00"))
        self.store.update(tid, "save_notes", notes="Versioning Enabled.")
        self.store.update(tid, "save_notes", notes="Versioning Enabled. Encryption SSE-S3.")
        self.store.update(tid, "complete", resolution="Documented configuration.")
        setup_tickets(self.paths["corporate"])
        row = TicketStore(self.paths["corporate"]).list()[0]
        self.assertEqual(row["status"], "resolved")
        self.assertEqual(row["investigation_notes"], "Versioning Enabled. Encryption SSE-S3.")
        self.assertEqual(row["resolution"], "Documented configuration.")
        self.assertTrue(row["assigned_at"] <= row["started_at"] <= row["completed_at"])

    def test_invalid_transitions_do_not_mutate_records(self):
        tid = self.store.create(**self.fields)
        before = self.store.list()
        for action in ("save_notes", "complete", "reopen", "bad"):
            with self.assertRaises(TicketError):
                self.store.update(tid, action, notes="note", resolution="done")
        self.assertEqual(before, self.store.list())
        self.store.update(tid, "start")
        before = self.store.list()
        with self.assertRaises(TicketError):
            self.store.update(tid, "start")
        self.assertEqual(before, self.store.list())

    def test_completion_requires_resolution_and_freezes_record(self):
        tid = self.store.create(**self.fields)
        self.store.update(tid, "start")
        before = self.store.list()
        for resolution in ("", "   ", "x"*4001):
            with self.assertRaises(TicketError):
                self.store.update(tid, "complete", resolution=resolution)
        self.assertEqual(before, self.store.list())
        self.store.update(tid, "complete", resolution="Done")
        complete = self.store.list()
        for action in ("start", "save_notes", "complete", "reopen"):
            with self.assertRaises(TicketError):
                self.store.update(tid, action, notes="changed", resolution="changed")
        self.assertEqual(complete, self.store.list())

    def test_note_limit_and_ticket_isolation(self):
        tid = self.store.create(**self.fields)
        self.store.update(tid, "start")
        self.store.update(tid, "save_notes", notes="Original")
        with self.assertRaises(TicketError):
            self.store.update(tid, "save_notes", notes="x"*8001)
        with self.assertRaises(TicketNotFound):
            TicketStore(self.paths["sandbox"]).update(tid, "complete", resolution="Wrong environment")
        self.assertEqual(self.store.list()[0]["investigation_notes"], "Original")
        self.assertEqual(self.store.list()[0]["status"], "in_progress")

    def test_stage_a_metadata_upgrade_without_reset(self):
        path = self.paths["corporate"].with_name("stage-a.db")
        initialize(path)
        with connect(path) as conn:
            conn.execute("INSERT INTO tickets (id,title,priority,status) VALUES ('OLD','Stage A','low','open')")
            conn.execute("""CREATE TABLE ticket_details (
                ticket_id TEXT PRIMARY KEY REFERENCES tickets(id), service TEXT NOT NULL,
                difficulty TEXT NOT NULL, assignee TEXT NOT NULL, expected_outcome TEXT NOT NULL,
                assigned_at TEXT NOT NULL, completed_at TEXT, investigation_notes TEXT NOT NULL DEFAULT ''
            )""")
            conn.execute("""INSERT INTO ticket_details
                (ticket_id,service,difficulty,assignee,expected_outcome,assigned_at)
                VALUES ('OLD','IAM','Beginner','Engineer John','Inspect','2026-01-01T00:00:00+00:00')""")
        setup_tickets(path)
        setup_tickets(path)
        upgrade = TicketStore(path)
        self.assertEqual(upgrade.list()[0]["assigned_at"], "2026-01-01T00:00:00+00:00")
        self.assertIsNone(upgrade.list()[0]["started_at"])
        upgrade.update("OLD", "start")
        self.assertEqual(upgrade.list()[0]["status"], "in_progress")

    def test_legacy_record_remains_read_only(self):
        with connect(self.paths["corporate"]) as conn:
            conn.execute("INSERT INTO tickets (id,title,priority,status) VALUES ('legacy','Old','low','open')")
        with self.assertRaises(TicketError):
            self.store.update("legacy", "start")
        self.assertEqual(self.store.list()[0]["status"], "open")

    def test_catalog_search_by_title_or_id_case_insensitive(self):
        tid = self.store.create(**self.fields)
        self.store.create(**{**self.fields, "title":"Review worker health"})
        rows, total = self.store.catalog(search="APPLICATION LOGS")
        self.assertEqual(total, 2)
        self.assertEqual([row["id"] for row in rows], [tid])
        self.assertEqual([row["id"] for row in self.store.catalog(search=tid.lower())[0]], [tid])
        self.assertEqual(self.store.catalog(search="no match"), ([], 2))

    def test_catalog_filters_combine_and_clear(self):
        first = self.store.create(**self.fields)
        second = self.store.create(**{**self.fields, "title":"IAM check", "service":"IAM",
                                      "priority":"low", "difficulty":"Intermediate"})
        self.store.update(first, "start")
        self.store.update(first, "complete", resolution="Done")
        self.assertEqual([row["id"] for row in self.store.catalog(status="resolved")[0]], [first])
        self.assertEqual([row["id"] for row in self.store.catalog(service="IAM", priority="low",
                         difficulty="Intermediate", status="open")[0]], [second])
        self.assertEqual(self.store.catalog(status="resolved", service="IAM"), ([], 2))
        self.assertEqual(len(self.store.catalog()[0]), 2)

    def test_catalog_invalid_filters(self):
        for name, value in (("status","bad"),("service","bad"),("priority","bad"),
                            ("difficulty","bad"),("search","x"*121)):
            with self.subTest(name=name):
                with self.assertRaises(TicketError):
                    self.store.catalog(**{name:value})

    def test_ticket_detail_isolation_and_legacy_lookup(self):
        tid = self.store.create(**self.fields)
        self.assertEqual(self.store.get(tid)["title"], self.fields["title"])
        with self.assertRaises(TicketNotFound):
            TicketStore(self.paths["sandbox"]).get(tid)
        with self.assertRaises(TicketNotFound):
            self.store.get("' OR 1=1 --")
        with connect(self.paths["corporate"]) as conn:
            conn.execute("INSERT INTO tickets (id,title,priority,status) VALUES ('legacy','Old','low','resolved')")
        self.assertEqual(self.store.get("legacy")["status"], "resolved")
        self.assertIsNone(self.store.get("legacy")["service"])
