"""Read-only GitHub assignment transport. No checkout, push, or resource execution."""
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .database import connect
from .learner import load_learner_name
from .environments import ENVIRONMENTS
from .ticketing import TicketError, insert_assignment, validate_fields, validate_scenario_reference
from .ticket_numbers import attach_ticket_databases, allocate_numbers

MAX_BYTES = 512 * 1024
MAX_TICKETS = 200
CONFIG_NAME = "ticket-inbox-url.txt"
INBOX_URL = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+\.git")
ID_PATTERN = re.compile(r"PT-[0-9A-F]{12}")
FIELDS = ("title", "description", "priority", "service", "difficulty", "expected_outcome")


@dataclass(frozen=True)
class AssignmentSnapshot:
    standard: bytes
    incidents: bytes | None = None


class SyncError(ValueError):
    """User-facing failure; never includes Git stderr or credentials."""


def inbox_url(paths):
    config = Path(paths["sandbox"]).parent / CONFIG_NAME
    try:
        with config.open("r", encoding="utf-8-sig") as handle:
            url = handle.read(513).strip()
    except (OSError, UnicodeError):
        raise SyncError("Ticket inbox is not configured. Set the private GitHub inbox URL in data/ticket-inbox-url.txt.") from None
    if len(url) > 512 or not INBOX_URL.fullmatch(url):
        raise SyncError("Ticket inbox must be a GitHub HTTPS repository URL ending in .git; do not include credentials.")
    return url


def fetch_assignments(url):
    """Fetch just a shallow main-branch snapshot into an isolated temporary bare repo."""
    if not INBOX_URL.fullmatch(url):
        raise SyncError("Invalid GitHub HTTPS inbox URL.")
    env = {key: value for key, value in os.environ.items() if key not in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT")}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")
    try:
        with tempfile.TemporaryDirectory(prefix="cloudops-inbox-") as folder:
            def git(*args):
                return subprocess.run(
                    ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
                     "-c", "http.followRedirects=false", *args],
                    cwd=folder, env=env, capture_output=True, check=True, timeout=20).stdout

            git("init", "--bare", "--template=")
            git("fetch", "--depth=1", "--no-tags", "--no-recurse-submodules", "--no-auto-gc",
                url, "refs/heads/main")
            def read_manifest(filename, limit):
                target = "FETCH_HEAD:" + filename
                if git("cat-file", "-t", target).strip() != b"blob":
                    raise SyncError(f"Ticket inbox {filename} is not a file.")
                if int(git("cat-file", "-s", target)) > limit:
                    raise SyncError("Combined ticket inbox exceeds the 512 KiB limit.")
                return git("cat-file", "blob", target)

            standard = read_manifest("assignments.json", MAX_BYTES)
            # An optional separate file leaves the V0.3 assignments.json
            # format intact, and both blobs come from the same fetched commit.
            listing = git("ls-tree", "FETCH_HEAD", "--", "incident-assignments.json").strip()
            incidents = None
            if listing:
                mode = listing.split(None, 1)[0]
                if mode not in (b"100644", b"100755"):
                    raise SyncError("Incident assignment manifest must be a regular file.")
                incidents = read_manifest("incident-assignments.json", MAX_BYTES - len(standard))
            return AssignmentSnapshot(standard, incidents)
    except subprocess.TimeoutExpired:
        raise SyncError("Ticket sync timed out. Check your connection and try Sync tickets again.") from None
    except (OSError, subprocess.CalledProcessError):
        raise SyncError("Cannot read the GitHub inbox. Check your connection, Git credentials, repository access and assignments.json on main.") from None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SyncError("Ticket inbox contains duplicate JSON keys.")
        result[key] = value
    return result


def parse_assignments(payload, *, incident=False):
    """Validate the complete batch before opening a database write transaction."""
    if not isinstance(payload, bytes) or len(payload) > MAX_BYTES:
        raise SyncError("Ticket inbox exceeds the 512 KiB limit or is not UTF-8 data.")
    try:
        document = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, SyncError):
            raise
        raise SyncError("Ticket inbox is not valid UTF-8 JSON.") from None
    if (not isinstance(document, dict) or set(document) != {"schema_version", "tickets"}
            or type(document["schema_version"]) is not int or document["schema_version"] != 1
            or not isinstance(document["tickets"], list) or len(document["tickets"]) > MAX_TICKETS):
        raise SyncError("Invalid ticket inbox schema (version 1, at most 200 assignments).")
    rows, seen = [], set()
    for index, row in enumerate(document["tickets"], 1):
        expected_fields = {"id", "environment", "assigned_at", *FIELDS}
        if incident:
            expected_fields.update(("scenario_key", "scenario_variant"))
        if not isinstance(row, dict) or set(row) != expected_fields:
            raise SyncError(f"Assignment {index} has missing or unexpected fields.")
        tid, environment, stamp = row["id"], row["environment"], row["assigned_at"]
        if not isinstance(tid, str) or not ID_PATTERN.fullmatch(tid) or tid in seen:
            raise SyncError(f"Assignment {index} has an invalid or duplicate ticket ID.")
        if not isinstance(environment, str) or environment not in ENVIRONMENTS:
            raise SyncError(f"Assignment {index} has an invalid environment.")
        if not isinstance(stamp, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00", stamp):
            raise SyncError(f"Assignment {index} needs a UTC assignment timestamp.")
        try:
            datetime.fromisoformat(stamp)
            fields = validate_fields(**{key: row[key] for key in FIELDS})
            if incident:
                key, variant = validate_scenario_reference(
                    fields["service"], row["scenario_key"], row["scenario_variant"])
                if key is None:
                    raise TicketError("Incident assignment needs a scenario.")
                fields.update(scenario_key=key, scenario_variant=variant)
        except (TicketError, ValueError) as exc:
            raise SyncError(f"Assignment {index} has invalid ticket fields, date or scenario reference.") from None
        seen.add(tid)
        rows.append((tid, environment, stamp, fields))
    return rows


def import_assignments(paths, payload, incident_payload=None):
    if incident_payload is not None:
        if not isinstance(payload, bytes) or not isinstance(incident_payload, bytes) or len(payload) + len(incident_payload) > MAX_BYTES:
            raise SyncError("Combined ticket inbox exceeds the 512 KiB limit or is invalid.")
    rows = parse_assignments(payload)
    if incident_payload is not None:
        rows.extend(parse_assignments(incident_payload, incident=True))
    if len(rows) > MAX_TICKETS or len({row[0] for row in rows}) != len(rows):
        raise SyncError("Combined ticket inbox exceeds 200 assignments or contains duplicate ticket IDs.")
    counts = {"sandbox": 0, "corporate": 0, "existing": 0}
    assignee = load_learner_name(paths["sandbox"])
    # Fixed aliases and parameterized path/values; never accept a database path from inbox data.
    # The shared transaction checks IDs across both environments, so a remote environment
    # edit cannot duplicate or move a previously imported ticket.
    try:
        with connect(paths["sandbox"]) as conn:
            attach_ticket_databases(conn, paths)
            conn.execute("BEGIN IMMEDIATE")
            for tid, environment, stamp, fields in rows:
                if conn.execute("SELECT id FROM main.tickets WHERE id=? UNION ALL "
                                "SELECT id FROM corporate.tickets WHERE id=?", (tid, tid)).fetchone():
                    counts["existing"] += 1
                    continue
                insert_assignment(conn, "main" if environment == "sandbox" else "corporate",
                                  tid, stamp, fields, assignee=assignee)
                counts[environment] += 1
            allocate_numbers(conn, ("main", "corporate"))
    except (sqlite3.Error, OSError, ValueError):
        raise SyncError("Ticket inbox could not be saved locally. No assignments were imported; retry after checking the local database.") from None
    return counts


def sync_tickets(paths):
    snapshot = fetch_assignments(inbox_url(paths))
    return import_assignments(paths, snapshot.standard, snapshot.incidents)


def sync_summary(counts):
    return (f"Ticket sync complete — {counts['corporate']} new Corporate, "
            f"{counts['sandbox']} new Sandbox; {counts['existing']} already imported. "
            "Existing local work preserved.")
