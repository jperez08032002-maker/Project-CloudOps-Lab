"""Permanent human-readable incident numbers; canonical assignment IDs stay intact."""
import re
from pathlib import Path

from .database import connect


def setup_number_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ticket_numbers (
            ticket_id TEXT PRIMARY KEY REFERENCES tickets(id) ON DELETE CASCADE,
            number INTEGER NOT NULL UNIQUE CHECK(number > 0)
        )
    """)


def format_number(number):
    return f"INC{number:04d}"


def attach_ticket_databases(conn, paths):
    """Always lock the sandbox first; both environments allocate in one transaction."""
    conn.execute("ATTACH DATABASE ? AS corporate", (str(Path(paths["corporate"]).resolve()),))


def allocate_numbers(conn, schemas=("main",)):
    """Backfill only missing numbers, reserving small PT IDs before local records."""
    if not conn.in_transaction or any(s not in ("main", "corporate") for s in schemas):
        raise ValueError("Ticket number allocation requires a trusted write transaction.")
    used = set()
    missing = []
    for schema in schemas:
        for row in conn.execute(f"SELECT number FROM {schema}.ticket_numbers"):
            if row["number"] in used:
                raise ValueError("Duplicate existing incident numbers across environments.")
            used.add(row["number"])
        for row in conn.execute(f"""
            SELECT t.id, d.assigned_at FROM {schema}.tickets t
            LEFT JOIN {schema}.ticket_details d ON d.ticket_id=t.id
            LEFT JOIN {schema}.ticket_numbers n ON n.ticket_id=t.id
            WHERE n.ticket_id IS NULL
        """):
            match = re.fullmatch(r"PT-([0-9A-F]{12})", row["id"])
            preferred = int(match.group(1),16) if match else 0
            missing.append((preferred if 1 <= preferred <= 9999 else 0,
                            row["assigned_at"] or "", row["id"], schema))
    pending = []
    for preferred, stamp, tid, schema in sorted(missing):
        if preferred and preferred not in used:
            conn.execute(f"INSERT INTO {schema}.ticket_numbers VALUES (?,?)", (tid, preferred))
            used.add(preferred)
        else:
            pending.append((stamp, tid, schema))
    number = 1
    for _, tid, schema in sorted(pending):
        while number in used:
            number += 1
        conn.execute(f"INSERT INTO {schema}.ticket_numbers VALUES (?,?)", (tid, number))
        used.add(number)


def setup_ticket_numbers(paths):
    """One additive startup transaction across the complete local lab."""
    with connect(paths["sandbox"]) as conn:
        attach_ticket_databases(conn, paths)
        conn.execute("BEGIN IMMEDIATE")
        allocate_numbers(conn, ("main", "corporate"))
