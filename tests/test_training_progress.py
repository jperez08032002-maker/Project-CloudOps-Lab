"""Read-only training progress tests using synthetic local ticket records."""
import tempfile
import unittest
from pathlib import Path
from src.environments import setup_environments
from src.ticketing import TicketStore, setup_tickets
from src.ticket_sync import import_assignments
from src.training_progress import summarize_training
from test_ticket_sync import assignment, manifest


def record(tid, status="open", **metadata):
    return {"id": tid, "title": "Example", "service": "S3", "difficulty": "Beginner",
            "status": status, "assigned_at": "2026-01-01T00:00:00+00:00", **metadata}


class ProgressTests(unittest.TestCase):
    def test_empty_progress(self):
        data = summarize_training([])
        self.assertEqual(data["counts"], {"total": 0, "assigned": 0, "in_progress": 0,
                                         "completed": 0, "with_notes": 0, "completion_percent": 0})
        self.assertEqual(data["services"], [])
        self.assertEqual(data["difficulties"], [])
        self.assertEqual(data["records"], [])

    def test_status_counts_and_notes(self):
        data = summarize_training([
            record("A", investigation_notes="  "),
            record("B", "in_progress", investigation_notes="Investigating"),
            record("C", "resolved", investigation_notes="Observed data")])
        self.assertEqual(data["counts"], {"total": 3, "assigned": 1, "in_progress": 1,
                                         "completed": 1, "with_notes": 2, "completion_percent": 33})

    def test_service_and_difficulty_breakdowns(self):
        data = summarize_training([
            record("A"), record("B", "resolved"),
            record("C", "resolved", service="IAM", difficulty="Intermediate"),
            record("D", "in_progress", service="EC2", difficulty="Advanced")])
        self.assertEqual(data["services"], [{"label": "S3", "total": 2, "completed": 1},
                                            {"label": "IAM", "total": 1, "completed": 1},
                                            {"label": "EC2", "total": 1, "completed": 0}])
        self.assertEqual(data["difficulties"], [{"label": "Beginner", "total": 2, "completed": 1},
                                                {"label": "Intermediate", "total": 1, "completed": 1},
                                                {"label": "Advanced", "total": 1, "completed": 0}])
        self.assertEqual(data["counts"]["completion_percent"], 50)

    def test_legacy_records_included_without_invented_metadata(self):
        data = summarize_training([{"id": "LEGACY", "title": "Old record", "status": "resolved"}])
        self.assertEqual(data["counts"]["completed"], 1)
        self.assertEqual(data["counts"]["completion_percent"], 100)
        self.assertEqual(data["services"], [{"label": "Uncategorized", "total": 1, "completed": 1}])
        self.assertEqual(data["difficulties"], [{"label": "Not recorded", "total": 1, "completed": 1}])
        self.assertNotIn("completed_at", data["records"][0])

    def test_history_recent_activity_first_no_input_mutation(self):
        rows = [
            record("A", "resolved", completed_at="2026-01-03T00:00:00+00:00"),
            record("B", "in_progress", started_at="2026-01-04T00:00:00+00:00"),
            record("C", assigned_at="2026-01-02T00:00:00+00:00"),
            record("D", assigned_at=None),
        ]
        original = [dict(row) for row in rows]
        data = summarize_training(rows)
        self.assertEqual([ticket["id"] for ticket in data["records"]], ["B", "A", "C", "D"])
        self.assertEqual(rows, original)

    def test_incomplete_total_never_displays_full_completion(self):
        items = [record(str(i), "resolved") for i in range(999)] + [record("last")]
        self.assertEqual(summarize_training(items)["counts"]["completion_percent"], 99)

    def test_imported_and_local_tickets_reflect_live_lifecycle_and_isolation(self):
        with tempfile.TemporaryDirectory() as temp:
            paths = setup_environments(Path(temp) / "lab.db")
            for path in paths.values():
                setup_tickets(path)
            corp = TicketStore(paths["corporate"])
            sandbox = TicketStore(paths["sandbox"])
            local = corp.create(title="Local", description="Inspect", expected_outcome="Document",
                                service="IAM", difficulty="Intermediate", priority="low")
            payload = manifest(assignment(), assignment(id="PT-000000000002", environment="sandbox"))
            import_assignments(paths, payload)
            self.assertEqual(summarize_training(corp.list())["counts"]["total"], 2)
            self.assertEqual(summarize_training(sandbox.list())["counts"]["total"], 1)
            corp.update(local, "start")
            self.assertEqual(summarize_training(corp.list())["counts"]["in_progress"], 1)
            corp.update(local, "save_notes", notes="Reviewed")
            corp.update(local, "complete", resolution="Done")
            before = corp.list()
            import_assignments(paths, payload)
            data = summarize_training(corp.list())
            self.assertEqual(data["counts"]["completed"], 1)
            self.assertEqual(data["counts"]["with_notes"], 1)
            self.assertEqual(data["counts"]["completion_percent"], 50)
            self.assertEqual(corp.list(), before)
            self.assertEqual(summarize_training(sandbox.list())["counts"]["completed"], 0)
