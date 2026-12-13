import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from src.database import initialize, connect, tickets, events
from src.providers import SimulatedProvider
from src.dashboard import summarize

class FoundationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "lab.db"
        initialize(self.path)
        self.provider = SimulatedProvider(self.path)

    def test_empty_database(self):
        self.assertEqual(self.provider.list_resources(), [])
        self.assertEqual(tickets(self.path), [])
        self.assertEqual(events(self.path), [])
        self.assertEqual(summarize([], []), dict(resources=0, healthy=0, open=0, resolved=0))

    def test_resource_persistence_and_lookup(self):
        with connect(self.path) as conn:
            conn.execute("INSERT INTO resources VALUES (?, ?, ?, ?, ?, ?)",
                         ("r-1", "demo", "S3", "us-west-2", "healthy", json.dumps({"private": True})))
        initialize(self.path)
        resource = SimulatedProvider(self.path).get_resource("r-1")
        self.assertEqual(resource["configuration"], {"private": True})
        self.assertEqual(self.provider.list_resources(), [resource])
        self.assertIsNone(self.provider.get_resource("missing"))

    def test_ticket_summary(self):
        with connect(self.path) as conn:
            conn.executemany("INSERT INTO tickets (id,title,priority,status) VALUES (?,?,?,?)",
                             [("1","First","high","open"),("2","Second","medium","in_progress"),
                              ("3","Third","low","resolved")])
        self.assertEqual(summarize([], tickets(self.path)), dict(resources=0, healthy=0, open=2, resolved=1))

    def test_constraints(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with connect(self.path) as conn:
                conn.execute("INSERT INTO resources (id,name,service,region,status) VALUES ('bad','bad','S3','local','impossible')")
        with self.assertRaises(sqlite3.IntegrityError):
            with connect(self.path) as conn:
                conn.execute("INSERT INTO events (resource_id,severity,message,created_at) VALUES ('missing','info','test','now')")

    def test_safe_lookup(self):
        self.assertIsNone(self.provider.get_resource("' OR 1=1 --"))

    def test_events_read(self):
        with connect(self.path) as conn:
            conn.execute("INSERT INTO events (severity,message,created_at) VALUES ('info','test','now')")
        self.assertEqual(events(self.path)[0]["message"], "test")
