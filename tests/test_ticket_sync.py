"""Ticket inbox tests never contact the network."""
import json
import subprocess
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from src.database import connect
from src.environments import setup_environments
from src.ticketing import TicketStore, setup_tickets
from src.ticket_sync import (
    AssignmentSnapshot, CONFIG_NAME, MAX_BYTES, SyncError, fetch_assignments, import_assignments,
    inbox_url, parse_assignments, sync_tickets, sync_summary
)

URL = "https://github.com/example/private-inbox.git"


def assignment(**changes):
    return {
        "id": "PT-000000000001", "environment": "corporate",
        "assigned_at": "2026-01-01T00:00:00+00:00",
        "title": "Review Northstar logs", "description": "Inspect the fictional bucket.",
        "service": "S3", "priority": "medium", "difficulty": "Beginner",
        "expected_outcome": "Record the versioning setting.", **changes
    }


def manifest(*rows):
    return json.dumps({"schema_version": 1, "tickets": list(rows)}).encode("utf-8")


class InboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = setup_environments(Path(temp.name) / "lab.db")
        for path in self.paths.values():
            setup_tickets(path)
        self.corp = TicketStore(self.paths["corporate"])
        self.sandbox = TicketStore(self.paths["sandbox"])
        self.config = Path(temp.name) / CONFIG_NAME

    def test_import_both_environments(self):
        counts = import_assignments(self.paths, manifest(assignment(),
            assignment(id="PT-000000000002", environment="sandbox")))
        self.assertEqual(counts, {"corporate": 1, "sandbox": 1, "existing": 0})
        self.assertEqual(self.corp.list()[0]["status"], "open")
        self.assertEqual(self.corp.list()[0]["assignee"], "Engineer")
        self.assertEqual(self.corp.list()[0]["assigned_at"], assignment()["assigned_at"])
        self.assertEqual(self.sandbox.list()[0]["id"], "PT-000000000002")
        self.assertIn("1 new Corporate, 1 new Sandbox", sync_summary(counts))

    def test_repeat_and_remote_edits_preserve_completed_record(self):
        data = manifest(assignment())
        import_assignments(self.paths, data)
        tid = assignment()["id"]
        self.corp.update(tid, "start")
        self.corp.update(tid, "save_notes", notes="Existing investigation")
        self.corp.update(tid, "complete", resolution="Existing resolution")
        before = self.corp.list()
        self.assertEqual(import_assignments(self.paths, data)["existing"], 1)
        self.assertEqual(import_assignments(self.paths, manifest(assignment(
            title="Remote changed title", environment="sandbox")))["existing"], 1)
        self.assertEqual(self.corp.list(), before)
        self.assertEqual(self.sandbox.list(), [])
        import_assignments(self.paths, manifest())
        self.assertEqual(self.corp.list(), before)

    def test_bad_batch_is_rejected_before_any_write(self):
        good = assignment()
        for changes in ({"environment": "production"}, {"id": "CLD-000000000001"},
                        {"assigned_at": "2026-02-30T00:00:00+00:00"}, {"assigned_at": "2026-01-01"},
                        {"priority": []}, {"expected_outcome": " "}, {"service": "Real AWS"},
                        {"title": "x"*121}, {"description": "Bad\x00text"}, {"title": "\ud800"},
                        {"status": "resolved"}, {"command": "delete"}, {"notes": "overwrites"}):
            with self.subTest(changes=changes), self.assertRaises(SyncError):
                import_assignments(self.paths, manifest(good, assignment(**{"id": "PT-000000000002", **changes})))
        self.assertEqual(self.corp.list(), [])
        self.assertEqual(self.sandbox.list(), [])

    def test_schema_limits_and_duplicate_keys(self):
        for bad in (b"invalid", b"\xff", b"[]", b'{"schema_version":true,"tickets":[]}',
                    b'{"schema_version":1,"schema_version":1,"tickets":[]}',
                    b'{"schema_version":2,"tickets":[]}', b'{"schema_version":1,"tickets":[],"extra":0}',
                    b"x"*(MAX_BYTES+1), manifest(assignment(), assignment()),
                    manifest(*[assignment(id=f"PT-{n:012X}") for n in range(201)])):
            with self.subTest(payload=bad[:80]), self.assertRaises(SyncError):
                parse_assignments(bad)

    def test_transaction_failure_rolls_back_both_environments(self):
        with connect(self.paths["corporate"]) as conn:
            conn.execute("CREATE TRIGGER deny_import BEFORE INSERT ON tickets BEGIN SELECT RAISE(ABORT,'test'); END;")
        with self.assertRaises(SyncError):
            import_assignments(self.paths, manifest(
                assignment(environment="sandbox"), assignment(id="PT-000000000002")))
        self.assertEqual(self.sandbox.list(), [])
        self.assertEqual(self.corp.list(), [])

    def test_only_ticket_tables_change(self):
        def snapshot():
            with connect(self.paths["corporate"]) as conn:
                return {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
                        for table in ("resources", "s3_objects", "events")}
        before = snapshot()
        import_assignments(self.paths, manifest(assignment(description="<script> fictional SQL; DROP TABLE resources;")))
        self.assertEqual(snapshot(), before)
        self.assertIn("<script>", self.corp.list()[0]["description"])

    def test_config_requires_https_github_and_no_credentials(self):
        with self.assertRaises(SyncError):
            inbox_url(self.paths)
        for bad in ("http://github.com/example/inbox.git", "https://token@github.com/example/inbox.git",
                    "https://evil.example/example/inbox.git", "https://github.com/example/inbox.git?token=x",
                    "file:///tmp/repo", "https://github.com/example/inbox.git\n--help"):
            self.config.write_text(bad, encoding="utf-8")
            with self.subTest(bad=bad), self.assertRaises(SyncError):
                inbox_url(self.paths)
        self.config.write_text(URL + "\n", encoding="utf-8-sig")
        self.assertEqual(inbox_url(self.paths), URL)

    def test_fetch_reads_only_blob_without_checkout_or_push(self):
        payload = manifest(assignment())
        with patch("src.ticket_sync.subprocess.run") as run:
            run.side_effect = [Mock(stdout=x) for x in (b"", b"", b"blob\n", str(len(payload)).encode(), payload, b"")]
            self.assertEqual(fetch_assignments(URL), AssignmentSnapshot(payload))
            commands = [call.args[0] for call in run.call_args_list]
            self.assertIn("init", commands[0])
            self.assertIn("--bare", commands[0])
            self.assertIn("--depth=1", commands[1])
            self.assertIn(URL, commands[1])
            self.assertIn("refs/heads/main", commands[1])
            self.assertEqual(commands[-2][-3:], ["cat-file", "blob", "FETCH_HEAD:assignments.json"])
            self.assertEqual(commands[-1][-4:], ["ls-tree", "FETCH_HEAD", "--", "incident-assignments.json"])
            for call in run.call_args_list:
                self.assertNotIn("checkout", call.args[0])
                self.assertNotIn("push", call.args[0])
                self.assertNotIn("shell", call.kwargs)
                self.assertEqual(call.kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
                self.assertEqual(call.kwargs["timeout"], 20)
                self.assertTrue(call.kwargs["check"])

    def test_fetch_limits_size_and_object_type(self):
        for outputs in ((b"", b"", b"tree\n"), (b"", b"", b"blob\n", str(MAX_BYTES+1).encode())):
            with patch("src.ticket_sync.subprocess.run") as run:
                run.side_effect = [Mock(stdout=x) for x in outputs]
                with self.assertRaises(SyncError):
                    fetch_assignments(URL)
                self.assertEqual(run.call_count, len(outputs))

    def test_offline_and_auth_errors_do_not_expose_stderr_or_change_data(self):
        self.config.write_text(URL, encoding="utf-8")
        import_assignments(self.paths, manifest(assignment()))
        before = self.corp.list()
        for error in (subprocess.TimeoutExpired("git", 20),
                      subprocess.CalledProcessError(1, "git", stderr=b"SECRET-TOKEN"),
                      FileNotFoundError("git")):
            with patch("src.ticket_sync.subprocess.run", side_effect=error):
                with self.assertRaises(SyncError) as caught:
                    sync_tickets(self.paths)
                self.assertNotIn("SECRET-TOKEN", str(caught.exception))
                self.assertEqual(self.corp.list(), before)

    def test_sync_uses_config_and_imports_data(self):
        self.config.write_text(URL, encoding="utf-8")
        with patch("src.ticket_sync.fetch_assignments", return_value=AssignmentSnapshot(manifest(assignment()))) as fetch:
            self.assertEqual(sync_tickets(self.paths)["corporate"], 1)
            fetch.assert_called_once_with(URL)


    @unittest.skipUnless(shutil.which("git"), "Git required for transport integration")
    def test_real_git_snapshot_with_offline_fixture(self):
        # Use a disposable local Git repo only; redirect the test's fetch command
        # and permit the file protocol there, never in the production transport.
        with tempfile.TemporaryDirectory() as folder:
            fixture = Path(folder) / "fixture"
            fixture.mkdir()
            real_run = subprocess.run
            def fixture_git(*args):
                return real_run(["git", *args], cwd=fixture, check=True, capture_output=True)
            fixture_git("init", "--initial-branch=main")
            payload = manifest(assignment())
            (fixture / "assignments.json").write_bytes(payload)
            fixture_git("add", "assignments.json")
            fixture_git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgsign=false", "commit", "-m", "Fixture")
            def local_transport(command, **kwargs):
                if "fetch" in command:
                    command = [fixture.as_uri() if arg == URL else arg for arg in command]
                    command = command[:1] + ["-c", "protocol.file.allow=always"] + command[1:]
                return real_run(command, **kwargs)
            with patch("src.ticket_sync.subprocess.run", side_effect=local_transport):
                self.assertEqual(fetch_assignments(URL), AssignmentSnapshot(payload))
            incident_payload = manifest(assignment(id="PT-000000000004", service="EC2",
                scenario_key="ec2-stopped-v1", scenario_variant="default"))
            (fixture / "incident-assignments.json").write_bytes(incident_payload)
            fixture_git("add", "incident-assignments.json")
            fixture_git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgsign=false", "commit", "-m", "Add incident fixture")
            with patch("src.ticket_sync.subprocess.run", side_effect=local_transport):
                self.assertEqual(fetch_assignments(URL), AssignmentSnapshot(payload, incident_payload))
            self.assertEqual(fixture_git("status", "--porcelain").stdout, b"")
